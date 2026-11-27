# Fan-out на Elixir: процессы BEAM + Finch.
#
# Модель: каждый запрос выполняет процесс BEAM со своей кучей. Планировщик вытесняющий
# (по счётчику reductions), а не кооперативный, как у async/await и корутин.
#
# Две схемы лимита, обе lazy (в полёте не больше concurrency запросов):
#   --mode workers   (по умолчанию) concurrency долгоживущих процессов берут следующий
#                    индекс из общего :atomics-счётчика — без координатора.
#   --mode stream    идиоматичный Task.async_stream(max_concurrency:). Ловушка: один процесс
#                    запускает все задачи и принимает их ответы. На каждую новую задачу он
#                    ждёт подтверждения выборочным receive ({:spawned, {^ref, ^n}, pid}), а
#                    перед ним в ящике лежат тысячи ответов завершённых задач — receive
#                    просматривает их все. При лимите 10 000 это ~20K сообщений в ящике,
#                    O(лимит) на запрос и весь fan-out на одном ядре: 21 с против 3 с.
#
# Отмена — не кооперативная. Задачи связаны (link) с процессом-владельцем:
#   - fail-fast: задача падает с исключением -> падает владелец -> сигнал выхода убивает
#     остальные задачи в любой точке, без проверок отмены в коде;
#   - дедлайн: главный процесс убивает владельца через Process.exit(pid, :kill).
# Сокет принадлежит процессу, который взял соединение из пула Finch, поэтому при смерти
# процесса BEAM закрывает сокет сам — сервер видит обрыв запроса.
#
# --pools K   число пулов Finch (count); на этом сценарии ни на что не влияет — пул не узкое место.
# --warmup-n  сначала прогнать K запросов (пул соединений), мерить второй проход.
# Флаги BEAM (busy wait выключен) — в rel/vm.args.eex.
#
# Сборка: MIX_ENV=prod mix release
# Запуск: _build/prod/rel/fanout/bin/fanout eval Fanout.main --n 1000 --concurrency 100

defmodule Fanout do
  @finch Fanout.Finch

  def main do
    {opts, _, invalid} =
      OptionParser.parse(System.argv(),
        strict: [
          url: :string,
          n: :integer,
          concurrency: :integer,
          timeout_ms: :integer,
          fail_at: :integer,
          warmup_n: :integer,
          pools: :integer,
          mode: :string
        ]
      )

    if invalid != [], do: raise("unknown flags: #{inspect(invalid)}")

    base = Keyword.get(opts, :url, "http://127.0.0.1:8080")
    n = Keyword.get(opts, :n, 1000)
    concurrency = Keyword.get(opts, :concurrency, 100)
    timeout_ms = Keyword.get(opts, :timeout_ms, 30_000)
    fail_at = Keyword.get(opts, :fail_at, -1)
    warmup_n = Keyword.get(opts, :warmup_n, 0)
    pools = Keyword.get(opts, :pools, 1)
    mode = Keyword.get(opts, :mode, "workers")

    # Пул >= concurrency: при count > 1 Finch выбирает пул случайно, поэтому каждому
    # даём полный размер (соединения открываются лениво, лишних не будет больше, чем
    # реально понадобилось), а время ожидания соединения не ограничиваем.
    {:ok, _} =
      Finch.start_link(
        name: @finch,
        pools: %{default: [size: concurrency, count: pools]}
      )

    if warmup_n > 0 do
      w = fanout(mode, base, warmup_n, concurrency, 600_000, -1)
      if w.status != "ok", do: raise("warm-up failed: #{w.error}")
    end

    cpu0 = cpu_ms()
    r = fanout(mode, base, n, concurrency, timeout_ms, fail_at)
    phase_cpu = cpu_ms() - cpu0

    lang =
      "elixir" <> if(mode == "stream", do: "-stream", else: "") <>
        if(warmup_n > 0, do: "-warm", else: "")

    error =
      if r.error, do: ~s(,"error":"#{String.replace(r.error, ~s("), "'")}"), else: ""

    IO.puts(
      ~s({"lang":"#{lang}","n":#{n},"concurrency":#{concurrency},"ok":#{r.ok},) <>
        ~s("status":"#{r.status}","elapsed_ms":#{:erlang.float_to_binary(r.elapsed_ms, decimals: 3)},) <>
        ~s("warmup_n":#{warmup_n},"phase_cpu_ms":#{:erlang.float_to_binary(phase_cpu, decimals: 1)}#{error}})
    )

    System.halt(if r.status == "ok", do: 0, else: 1)
  end

  def fanout(mode, base, n, concurrency, timeout_ms, fail_at) do
    ok = :counters.new(1, [:write_concurrency])
    start = System.monotonic_time(:microsecond)
    elapsed = fn -> (System.monotonic_time(:microsecond) - start) / 1000 end

    # Владелец потока — отдельный процесс без link к главному: его падение (fail-fast)
    # не должно убить главный процесс, только сообщить через монитор.
    job = fn i ->
      path = if i == fail_at, do: "/fail/", else: "/item/"
      fetch!(base <> path <> Integer.to_string(i), i, timeout_ms)
      :counters.add(ok, 1, 1)
    end

    {pid, ref} =
      spawn_monitor(fn ->
        case mode do
          "stream" -> run_stream(job, n, concurrency)
          "workers" -> run_workers(job, n, concurrency)
        end
      end)

    receive do
      {:DOWN, ^ref, :process, ^pid, :normal} ->
        %{ok: :counters.get(ok, 1), status: "ok", error: nil, elapsed_ms: elapsed.()}

      {:DOWN, ^ref, :process, ^pid, reason} ->
        %{ok: :counters.get(ok, 1), status: "failed", error: reason_text(reason), elapsed_ms: elapsed.()}
    after
      timeout_ms ->
        # :kill нельзя перехватить; связанные задачи получают сигнал выхода и умирают.
        Process.exit(pid, :kill)
        receive do: ({:DOWN, ^ref, :process, ^pid, _} -> :ok)
        %{ok: :counters.get(ok, 1), status: "timeout", error: "deadline exceeded", elapsed_ms: elapsed.()}
    end
  end

  defp run_stream(job, n, concurrency) do
    0..(n - 1)//1
    |> Task.async_stream(job, max_concurrency: concurrency, ordered: false, timeout: :infinity)
    |> Stream.run()
  end

  # C долгоживущих процессов берут следующий индекс из общего счётчика — без координатора.
  # spawn_link: падение воркера убивает владельца, а с ним и остальных воркеров (fail-fast).
  defp run_workers(job, n, concurrency) do
    next = :atomics.new(1, [])
    workers = min(concurrency, n)
    for _ <- 1..workers//1, do: spawn_link(fn -> worker(job, next, n) end) |> Process.monitor()
    await_workers(workers)
  end

  defp await_workers(0), do: :ok

  defp await_workers(k) do
    receive do: ({:DOWN, _, :process, _, :normal} -> await_workers(k - 1))
  end

  defp worker(job, next, n) do
    i = :atomics.add_get(next, 1, 1) - 1

    if i < n do
      job.(i)
      worker(job, next, n)
    end
  end

  defp fetch!(url, id, timeout_ms) do
    # Таймауты Finch по умолчанию (5 с на выдачу соединения, 15 с на ответ) отключаем:
    # дедлайн общий на всю операцию.
    case Finch.build(:get, url)
         |> Finch.request(@finch, pool_timeout: timeout_ms, receive_timeout: timeout_ms) do
      {:ok, %Finch.Response{status: 200, body: body}} ->
        if parse_id(body) != id, do: raise("item #{id}: bad body #{body}")

      {:ok, %Finch.Response{status: status}} ->
        raise "item #{id}: HTTP #{status}"

      {:error, e} ->
        raise "item #{id}: #{Exception.message(e)}"
    end
  end

  # Ответ фиксированный — {"id":N}; как и в Java-варианте, полный JSON-парсер не нужен.
  # Без регулярки: на OTP 28+ скомпилированный regex нельзя держать в константе модуля.
  defp parse_id(body) do
    with {pos, len} <- :binary.match(body, ~s("id")),
         rest = binary_part(body, pos + len, byte_size(body) - pos - len),
         ":" <> rest <- String.trim_leading(rest),
         {got, _} <- Integer.parse(String.trim_leading(rest)) do
      got
    else
      _ -> nil
    end
  end

  defp reason_text({%{__exception__: true} = e, _stack}), do: Exception.message(e)
  defp reason_text(reason), do: inspect(reason)

  # CPU процесса (user + system). На Linux — /proc/self/stat (тики по 10 мс),
  # иначе — суммарное время потоков BEAM.
  defp cpu_ms do
    case File.read("/proc/self/stat") do
      {:ok, stat} ->
        # Поле 2 (имя) в скобках и может содержать пробелы — режем по последней ")".
        [_, rest] = String.split(stat, ") ", parts: 2)
        fields = String.split(rest)
        ticks = String.to_integer(Enum.at(fields, 11)) + String.to_integer(Enum.at(fields, 12))
        ticks * 10.0

      _ ->
        {total, _} = :erlang.statistics(:runtime)
        total * 1.0
    end
  end
end
