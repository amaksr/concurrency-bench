# Сценарий 03 на Elixir. Планировщиков BEAM по умолчанию столько, сколько доступно ядер
# (affinity учитывается). Процесс, который долго считает, планировщик вытесняет по счётчику
# редукций, поэтому CPU-работа не блокирует остальные процессы — но и быстрее от этого не становится.
#
#   --mode stream   (по умолчанию) Task.async_stream с max_concurrency = числу планировщиков:
#                   процесс на задачу, запуском и сбором результатов занят один процесс-координатор.
#   --mode workers  по процессу на планировщик; номер следующей задачи — из общего :atomics,
#                   результат — одно сообщение от каждого worker'а (как в сценарии 01).
#
# Сборка: MIX_ENV=prod mix release
# Запуск: _build/prod/rel/cpu/bin/cpu eval Cpu.main --tasks 1000 --iters 500000

defmodule Cpu do
  import Bitwise

  def main do
    {opts, _, _} =
      OptionParser.parse(System.argv(), strict: [tasks: :integer, iters: :integer, mode: :string])

    tasks = Keyword.get(opts, :tasks, 1000)
    iters = Keyword.get(opts, :iters, 500_000)
    mode = Keyword.get(opts, :mode, "stream")
    workers = System.schedulers_online()

    cpu0 = cpu_ms()
    t0 = System.monotonic_time(:microsecond)

    {ok, sum} =
      case mode do
        "stream" -> run_stream(tasks, iters, workers)
        "workers" -> run_workers(tasks, iters, workers)
      end

    compute_ms = (System.monotonic_time(:microsecond) - t0) / 1000
    cpu = cpu_ms() - cpu0
    lang = if mode == "workers", do: "elixir-workers", else: "elixir"

    IO.puts(
      ~s({"lang":"#{lang}","tasks":#{tasks},"iters":#{iters},"workers":#{workers},"ok":#{ok},) <>
        ~s("status":"ok","checksum":#{sum},"compute_ms":#{fmt(compute_ms, 3)},"phase_cpu_ms":#{fmt(cpu, 1)}})
    )

    System.halt(0)
  end

  defp run_stream(tasks, iters, workers) do
    1..tasks//1
    |> Task.async_stream(&work(&1, iters), max_concurrency: workers, ordered: false, timeout: :infinity)
    |> Enum.reduce({0, 0}, fn {:ok, x}, {n, acc} -> {n + 1, bxor(acc, x)} end)
  end

  defp run_workers(tasks, iters, workers) do
    next = :atomics.new(1, [])
    me = self()

    for _ <- 1..workers//1 do
      spawn_link(fn -> send(me, {:part, pull(next, tasks, iters, 0, 0)}) end)
    end

    Enum.reduce(1..workers//1, {0, 0}, fn _, {n, acc} ->
      receive do: ({:part, {k, x}} -> {n + k, bxor(acc, x)})
    end)
  end

  # Берёт номера задач из общего счётчика, пока они не кончатся: {сколько сделал, XOR результатов}.
  defp pull(next, tasks, iters, done, acc) do
    i = :atomics.add_get(next, 1, 1)

    if i > tasks,
      do: {done, acc},
      else: pull(next, tasks, iters, done + 1, bxor(acc, work(i, iters)))
  end

  # Целые BEAM — до 60 бит без выделения памяти, поэтому сдвиг влево обрезаем до 32 бит.
  defp work(x, 0), do: x

  defp work(x, k) do
    x = bxor(x, band(x <<< 13, 0xFFFFFFFF))
    x = bxor(x, x >>> 17)
    x = bxor(x, band(x <<< 5, 0xFFFFFFFF))
    work(x, k - 1)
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
