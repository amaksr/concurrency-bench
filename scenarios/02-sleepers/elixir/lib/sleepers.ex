# Сценарий 02 на Elixir: N процессов BEAM ждут сообщения :go.
#
# Процесс BEAM — своя куча и стек (стартовая куча 233 слова ≈ 1,9 КБ) плюс структура процесса;
# сборка мусора у каждого процесса своя. По умолчанию (--mode spawn) — голый spawn и счётчик
# ответов; --mode task — идиоматичные Task.async + Task.await_many (квадратичны на миллионе).
# Широковещательного примитива в BEAM нет: шлагбаум — сообщение каждому процессу.
#
# Сборка: MIX_ENV=prod mix release
# Запуск: _build/prod/rel/sleepers/bin/sleepers eval Sleepers.main --n 1000000

defmodule Sleepers do
  def main do
    {opts, _, _} = OptionParser.parse(System.argv(), strict: [n: :integer, mode: :string])
    n = Keyword.get(opts, :n, 100_000)
    mode = Keyword.get(opts, :mode, "spawn")

    parked = :atomics.new(1, [])
    me = self()

    rss_base = rss_kb()
    cpu0 = cpu_ms()
    t0 = System.monotonic_time(:microsecond)

    park = fn ->
      if :atomics.add_get(parked, 1, 1) == n, do: send(me, :all_parked)
      receive do: (:go -> :ok)
    end

    # task  — Task.async (link + монитор) и Task.await_many;
    # spawn — голый spawn, каждый процесс по пробуждении шлёт :done, главный считает ответы.
    pids =
      case mode do
        "task" -> for _ <- 1..n//1, do: Task.async(park)
        "spawn" -> for _ <- 1..n//1, do: spawn(fn -> park.(); send(me, :done) end)
      end

    receive do: (:all_parked -> :ok)
    spawn_ms = (System.monotonic_time(:microsecond) - t0) / 1000
    rss_parked = rss_kb()

    t1 = System.monotonic_time(:microsecond)

    ok =
      case mode do
        "task" ->
          for t <- pids, do: send(t.pid, :go)
          pids |> Task.await_many(:infinity) |> length()

        "spawn" ->
          for pid <- pids, do: send(pid, :go)
          count_done(n, 0)
      end

    release_ms = (System.monotonic_time(:microsecond) - t1) / 1000
    cpu = cpu_ms() - cpu0

    status = if ok == n, do: "ok", else: "failed"

    IO.puts(
      ~s({"lang":"elixir#{if mode == "task", do: "-task", else: ""}","n":#{n},"ok":#{ok},"status":"#{status}",) <>
        ~s("spawn_ms":#{fmt(spawn_ms, 3)},"release_ms":#{fmt(release_ms, 3)},) <>
        ~s("rss_base_kb":#{rss_base},"rss_parked_kb":#{rss_parked},"phase_cpu_ms":#{fmt(cpu, 1)}})
    )

    System.halt(if status == "ok", do: 0, else: 1)
  end

  defp count_done(n, n), do: n

  defp count_done(n, k) do
    receive do: (:done -> count_done(n, k + 1))
  end

  defp fmt(x, d), do: :erlang.float_to_binary(x * 1.0, decimals: d)

  defp rss_kb do
    case File.read("/proc/self/status") do
      {:ok, s} ->
        [_, v | _] = Regex.run(~r/VmRSS:\s+(\d+)/, s)
        String.to_integer(v)

      _ ->
        0
    end
  end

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
