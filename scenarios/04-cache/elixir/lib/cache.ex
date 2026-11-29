# Сценарий 04 на Elixir: общий кэш. Общей памяти между процессами BEAM нет — общий кэш делают
# либо процессом (GenServer владеет словарём, остальные шлют ему сообщения), либо таблицей ETS
# (хранилище вне куч процессов с собственными блокировками).
#
#   --part hits --mode ets        ETS :set с read_concurrency и write_concurrency, по процессу на планировщик.
#   --part hits --mode genserver  GenServer со словарём Map: все обращения — сообщения одному процессу.
#   --part flight                 процесс на запрос; GenServer копит ждущих ключа и запускает одну загрузку
#                                 в отдельном процессе, ответы — GenServer.reply, когда загрузка придёт.
#
# Сборка: MIX_ENV=prod mix release
# Запуск: _build/prod/rel/cache/bin/cache eval Cache.main --part hits --mode ets --ops 2000000

defmodule Cache do
  import Bitwise

  @m 0xFFFFFFFF

  def main do
    {opts, _, _} =
      OptionParser.parse(System.argv(),
        strict: [
          part: :string, mode: :string, ops: :integer, keys: :integer, write_pct: :integer,
          requests: :integer, load_ms: :integer
        ]
      )

    {status, json} =
      case Keyword.get(opts, :part, "hits") do
        "flight" -> flight(opts)
        _ -> hits(opts)
      end

    IO.puts(json)
    System.halt(if status == :ok, do: 0, else: 1)
  end

  # Произведение 32-битных чисел выходит за 60 бит малого целого BEAM и становится bignum — как
  # и в сценарии 03, это цена арифметики BEAM, одинаковая для обоих вариантов hits.
  def mix(x) do
    x = bxor(x, x >>> 16)
    x = band(x * 0x7FEB352D, @m)
    x = bxor(x, x >>> 15)
    x = band(x * 0x846CA68B, @m)
    bxor(x, x >>> 16)
  end

  def val(k), do: mix(bxor(k, 0xA5A5A5A5))

  # ---------- hits ----------

  defp hits(opts) do
    ops = Keyword.get(opts, :ops, 2_000_000)
    keys = Keyword.get(opts, :keys, 100_000)
    write_pct = Keyword.get(opts, :write_pct, 5)
    mode = Keyword.get(opts, :mode, "ets")
    workers = System.schedulers_online()

    store =
      case mode do
        "genserver" ->
          {:ok, pid} = GenServer.start_link(Cache.Server, Map.new(0..(keys - 1)//1, &{&1, val(&1)}))
          {:gs, pid}

        _ ->
          t = :ets.new(:cache, [:set, :public, read_concurrency: true, write_concurrency: true])
          for k <- 0..(keys - 1)//1, do: :ets.insert(t, {k, val(k)})
          {:ets, t}
      end

    cpu0 = cpu_ms()
    t0 = System.monotonic_time(:microsecond)
    me = self()

    for w <- 0..(workers - 1)//1 do
      lo = div(w * ops, workers)
      hi = div((w + 1) * ops, workers)
      spawn_link(fn -> send(me, {:part, run_range(store, lo, hi, keys, write_pct, {0, 0, 0, 0})}) end)
    end

    {sum, reads, writes, missing} =
      Enum.reduce(1..workers//1, {0, 0, 0, 0}, fn _, {s, r, w, m} ->
        receive do: ({:part, {s2, r2, w2, m2}} -> {band(s + s2, @m), r + r2, w + w2, m + m2})
      end)

    compute_ms = (System.monotonic_time(:microsecond) - t0) / 1000
    cpu = cpu_ms() - cpu0
    status = if missing == 0, do: :ok, else: :failed

    {status,
     ~s({"lang":"elixir-#{mode}","part":"hits","ops":#{ops},"keys":#{keys},"write_pct":#{write_pct},) <>
       ~s("workers":#{workers},"reads":#{reads},"writes":#{writes},"missing":#{missing},"checksum":#{sum},) <>
       ~s("status":"#{status}","compute_ms":#{fmt(compute_ms, 3)},"phase_cpu_ms":#{fmt(cpu, 1)}})}
  end

  defp run_range(_store, i, hi, _keys, _wp, acc) when i >= hi, do: acc

  defp run_range(store, i, hi, keys, write_pct, {s, r, w, m}) do
    h = mix(i + 1)
    g = mix(bxor(h, 0x9E3779B9))
    key = if rem(h >>> 8, 100) < 80, do: rem(g, div(keys, 100)), else: rem(g, keys)

    acc =
      if rem(h, 100) < write_pct do
        put(store, key, val(key))
        {s, r, w + 1, m}
      else
        case get(store, key) do
          nil -> {s, r, w, m + 1}
          v -> {band(s + v, @m), r + 1, w, m}
        end
      end

    run_range(store, i + 1, hi, keys, write_pct, acc)
  end

  defp get({:ets, t}, k) do
    case :ets.lookup(t, k) do
      [{_, v}] -> v
      [] -> nil
    end
  end

  defp get({:gs, pid}, k), do: GenServer.call(pid, {:get, k}, :infinity)

  defp put({:ets, t}, k, v), do: :ets.insert(t, {k, v})
  defp put({:gs, pid}, k, v), do: GenServer.call(pid, {:put, k, v}, :infinity)

  # ---------- flight ----------

  defp flight(opts) do
    requests = Keyword.get(opts, :requests, 10_000)
    keys = Keyword.get(opts, :keys, 100)
    load_ms = Keyword.get(opts, :load_ms, 100)
    {:ok, srv} = GenServer.start_link(Cache.Flight, load_ms)

    cpu0 = cpu_ms()
    t0 = System.monotonic_time(:microsecond)
    me = self()

    for j <- 0..(requests - 1)//1 do
      spawn_link(fn -> send(me, {:res, j, GenServer.call(srv, {:get, rem(j, keys)}, :infinity)}) end)
    end

    {ok, sum} =
      Enum.reduce(1..requests//1, {0, 0}, fn _, {ok, s} ->
        receive do
          {:res, j, v} -> {ok + if(v == val(rem(j, keys)), do: 1, else: 0), band(s + v, @m)}
        end
      end)

    compute_ms = (System.monotonic_time(:microsecond) - t0) / 1000
    cpu = cpu_ms() - cpu0
    loads = GenServer.call(srv, :loads)
    status = if ok == requests, do: :ok, else: :failed

    {status,
     ~s({"lang":"elixir","part":"flight","requests":#{requests},"keys":#{keys},"load_ms":#{load_ms},) <>
       ~s("workers":#{System.schedulers_online()},"loads":#{loads},"ok":#{ok},"checksum":#{sum},) <>
       ~s("status":"#{status}","compute_ms":#{fmt(compute_ms, 3)},"phase_cpu_ms":#{fmt(cpu, 1)}})}
  end

  defp fmt(x, d), do: :erlang.float_to_binary(x * 1.0, decimals: d)

  # CPU процесса (user + system): /proc/self/stat, тики по 10 мс; иначе — время потоков BEAM.
  defp cpu_ms do
    case File.read("/proc/self/stat") do
      {:ok, stat} ->
        [_, rest] = String.split(stat, ") ", parts: 2)
        fields = String.split(rest)
        (String.to_integer(Enum.at(fields, 11)) + String.to_integer(Enum.at(fields, 12))) * 10.0

      _ ->
        {total, _} = :erlang.statistics(:runtime)
        total * 1.0
    end
  end
end

defmodule Cache.Server do
  use GenServer

  @impl true
  def init(map), do: {:ok, map}

  @impl true
  def handle_call({:get, k}, _from, map), do: {:reply, Map.get(map, k), map}
  def handle_call({:put, k, v}, _from, map), do: {:reply, :ok, Map.put(map, k, v)}
end

defmodule Cache.Flight do
  use GenServer

  @impl true
  def init(load_ms), do: {:ok, %{load_ms: load_ms, cache: %{}, waiting: %{}, loads: 0}}

  @impl true
  def handle_call(:loads, _from, st), do: {:reply, st.loads, st}

  def handle_call({:get, k}, from, st) do
    case st.cache do
      %{^k => v} ->
        {:reply, v, st}

      _ ->
        case st.waiting do
          %{^k => froms} ->
            {:noreply, put_in(st.waiting[k], [from | froms])}

          _ ->
            srv = self()
            load_ms = st.load_ms

            spawn_link(fn ->
              Process.sleep(load_ms)
              send(srv, {:loaded, k, Cache.val(k)})
            end)

            {:noreply, %{st | waiting: Map.put(st.waiting, k, [from]), loads: st.loads + 1}}
        end
    end
  end

  @impl true
  def handle_info({:loaded, k, v}, st) do
    for from <- Map.fetch!(st.waiting, k), do: GenServer.reply(from, v)
    {:noreply, %{st | cache: Map.put(st.cache, k, v), waiting: Map.delete(st.waiting, k)}}
  end
end
