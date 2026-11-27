// Сценарий 03 на C#: Parallel.For поверх пула потоков .NET. Пул стартует с числом потоков,
// равным Environment.ProcessorCount (учитывает affinity и лимит CPU cgroup); у каждого
// потока своя частичная сумма (localInit / localFinally), общая — под lock в конце.
using System.Diagnostics;
using System.Globalization;

int tasks = 1000, iters = 2_000_000;
for (int i = 0; i + 1 < args.Length; i++)
{
    if (args[i] == "--tasks") tasks = int.Parse(args[i + 1]);
    if (args[i] == "--iters") iters = int.Parse(args[i + 1]);
}

var cpu0 = Process.GetCurrentProcess().TotalProcessorTime;
var sw = Stopwatch.StartNew();
uint sum = 0;
int ok = 0;
var gate = new object();
Parallel.For(0, tasks,
    () => (acc: 0u, n: 0),
    (i, _, local) => (local.acc ^ Work((uint)i + 1, iters), local.n + 1),
    local => { lock (gate) { sum ^= local.acc; ok += local.n; } });
double computeMs = sw.Elapsed.TotalMilliseconds;
double cpuMs = (Process.GetCurrentProcess().TotalProcessorTime - cpu0).TotalMilliseconds;

Console.WriteLine(string.Create(CultureInfo.InvariantCulture,
    $"{{\"lang\":\"csharp\",\"tasks\":{tasks},\"iters\":{iters},\"workers\":{Environment.ProcessorCount},"
    + $"\"ok\":{ok},\"status\":\"ok\",\"checksum\":{sum},\"compute_ms\":{computeMs:F3},\"phase_cpu_ms\":{cpuMs:F1}}}"));

static uint Work(uint seed, int iters)
{
    uint x = seed;
    for (int i = 0; i < iters; i++)
    {
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
    }
    return x;
}
