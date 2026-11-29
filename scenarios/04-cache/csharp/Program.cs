// Сценарий 04 на C#: общий кэш.
//
//   --part hits                ConcurrentDictionary<uint, uint>; Parallel.For на Environment.ProcessorCount
//                              исполнителей (пул потоков .NET).
//   --part flight              запрос — Task.Run (как запросы ASP.NET на потоках пула);
//                              cache.GetOrAdd(key, k => LoadAsync(k)). Документация прямо предупреждает:
//                              фабрика может вызваться несколько раз для одного ключа, в словарь попадёт один
//                              результат, но загрузки уже запущены.
//   --part flight --mode lazy  GetOrAdd(key, k => new Lazy<Task<uint>>(…)).Value: лишние Lazy создаются,
//                              но значение берут только у того, что попал в словарь, — загрузка одна.
using System.Collections.Concurrent;
using System.Diagnostics;
using System.Globalization;

string Arg(string name, string def)
{
    for (int i = 0; i + 1 < args.Length; i++) if (args[i] == name) return args[i + 1];
    return def;
}

string output = Arg("--part", "hits") == "flight"
    ? await Flight(int.Parse(Arg("--requests", "10000")), uint.Parse(Arg("--keys", "100")),
        int.Parse(Arg("--load-ms", "100")), Arg("--mode", "getoradd") == "lazy")
    : Hits(long.Parse(Arg("--ops", "20000000")), uint.Parse(Arg("--keys", "100000")), uint.Parse(Arg("--write-pct", "5")));
Console.WriteLine(output);
return output.Contains("\"status\":\"ok\"") ? 0 : 1;

static uint Mix(uint x)
{
    x ^= x >> 16;
    x *= 0x7feb352d;
    x ^= x >> 15;
    x *= 0x846ca68b;
    x ^= x >> 16;
    return x;
}

static uint Val(uint k) => Mix(k ^ 0xA5A5A5A5);

static double CpuMs() => Process.GetCurrentProcess().TotalProcessorTime.TotalMilliseconds;

static string Hits(long ops, uint keys, uint writePct)
{
    var c = new ConcurrentDictionary<uint, uint>(Environment.ProcessorCount, (int)keys * 2);
    for (uint k = 0; k < keys; k++) c[k] = Val(k);
    int workers = Environment.ProcessorCount;
    var parts = new (uint sum, long reads, long writes, long missing)[workers];
    uint hotN = keys / 100;

    var cpu0 = CpuMs();
    var sw = Stopwatch.StartNew();
    Parallel.For(0, workers, new ParallelOptions { MaxDegreeOfParallelism = workers }, w =>
    {
        uint sum = 0;
        long reads = 0, writes = 0, missing = 0;
        for (long i = w * ops / workers; i < (w + 1) * ops / workers; i++)
        {
            uint h = Mix((uint)(i + 1));
            uint g = Mix(h ^ 0x9E3779B9);
            uint key = (h >> 8) % 100 < 80 ? g % hotN : g % keys;
            if (h % 100 < writePct)
            {
                c[key] = Val(key);
                writes++;
            }
            else if (c.TryGetValue(key, out uint v))
            {
                sum += v;
                reads++;
            }
            else missing++;
        }
        parts[w] = (sum, reads, writes, missing);
    });
    double computeMs = sw.Elapsed.TotalMilliseconds;
    double cpuMs = CpuMs() - cpu0;

    uint total = 0;
    long r = 0, wr = 0, miss = 0;
    foreach (var p in parts) { total += p.sum; r += p.reads; wr += p.writes; miss += p.missing; }
    return string.Create(CultureInfo.InvariantCulture,
        $"{{\"lang\":\"csharp\",\"part\":\"hits\",\"ops\":{ops},\"keys\":{keys},\"write_pct\":{writePct},"
        + $"\"workers\":{workers},\"reads\":{r},\"writes\":{wr},\"missing\":{miss},\"checksum\":{total},"
        + $"\"status\":\"{(miss == 0 ? "ok" : "failed")}\",\"compute_ms\":{computeMs:F3},\"phase_cpu_ms\":{cpuMs:F1}}}");
}

static async Task<string> Flight(int requests, uint keys, int loadMs, bool lazy)
{
    long loads = 0;
    async Task<uint> LoadAsync(uint k)
    {
        Interlocked.Increment(ref loads);
        await Task.Delay(loadMs);
        return Val(k);
    }
    var plain = new ConcurrentDictionary<uint, Task<uint>>();
    var lazies = new ConcurrentDictionary<uint, Lazy<Task<uint>>>();
    Task<uint> Get(uint k) => lazy
        ? lazies.GetOrAdd(k, kk => new Lazy<Task<uint>>(() => LoadAsync(kk))).Value
        : plain.GetOrAdd(k, LoadAsync);

    var cpu0 = CpuMs();
    var sw = Stopwatch.StartNew();
    var tasks = new Task<uint>[requests];
    for (int j = 0; j < requests; j++)
    {
        uint key = (uint)j % keys;
        tasks[j] = Task.Run(() => Get(key));
    }
    uint[] results = await Task.WhenAll(tasks);
    double computeMs = sw.Elapsed.TotalMilliseconds;
    double cpuMs = CpuMs() - cpu0;

    int ok = 0;
    uint sum = 0;
    for (int j = 0; j < requests; j++)
    {
        if (results[j] == Val((uint)j % keys)) ok++;
        sum += results[j];
    }
    return string.Create(CultureInfo.InvariantCulture,
        $"{{\"lang\":\"{(lazy ? "csharp-lazy" : "csharp")}\",\"part\":\"flight\",\"requests\":{requests},"
        + $"\"keys\":{keys},\"load_ms\":{loadMs},\"workers\":{Environment.ProcessorCount},\"loads\":{loads},"
        + $"\"ok\":{ok},\"checksum\":{sum},\"status\":\"{(ok == requests ? "ok" : "failed")}\","
        + $"\"compute_ms\":{computeMs:F3},\"phase_cpu_ms\":{cpuMs:F1}}}");
}
