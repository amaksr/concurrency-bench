// Сценарий 02 на C#: N async-методов ждут общий TaskCompletionSource.
//
// async-метод — stackless: компилятор строит машину состояний; при первом await, который не завершён,
// она переезжает в кучу (box) вместе с объектом Task. Вызов async-метода выполняет его синхронно
// до первого await — так в .NET и «запускают» конкурентные операции (затем Task.WhenAll).
// RunContinuationsAsynchronously: продолжения после SetResult идут в пул потоков, а не выполняются
// по цепочке в потоке, который открыл шлагбаум.
using System.Diagnostics;
using System.Globalization;

int n = 100_000;
for (int i = 0; i + 1 < args.Length; i++)
    if (args[i] == "--n") n = int.Parse(args[i + 1]);

int parked = 0, done = 0;
var allParked = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
var gate = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);

long rssBase = RssKb();
var cpu0 = Process.GetCurrentProcess().TotalProcessorTime;
var sw = Stopwatch.StartNew();

var tasks = new Task[n];
for (int i = 0; i < n; i++) tasks[i] = Worker();
await allParked.Task;
double spawnMs = sw.Elapsed.TotalMilliseconds;
long rssParked = RssKb();

var t1 = Stopwatch.StartNew();
gate.SetResult();
await Task.WhenAll(tasks);
double releaseMs = t1.Elapsed.TotalMilliseconds;
double cpuMs = (Process.GetCurrentProcess().TotalProcessorTime - cpu0).TotalMilliseconds;

string status = done == n ? "ok" : "failed";
Console.WriteLine(string.Format(CultureInfo.InvariantCulture,
    "{{\"lang\":\"csharp\",\"n\":{0},\"ok\":{1},\"status\":\"{2}\",\"spawn_ms\":{3:F3},\"release_ms\":{4:F3}," +
    "\"rss_base_kb\":{5},\"rss_parked_kb\":{6},\"phase_cpu_ms\":{7:F1}}}",
    n, done, status, spawnMs, releaseMs, rssBase, rssParked, cpuMs));
return status == "ok" ? 0 : 1;

async Task Worker()
{
    if (Interlocked.Increment(ref parked) == n) allParked.SetResult();
    await gate.Task;
    Interlocked.Increment(ref done);
}

static long RssKb()
{
    try
    {
        foreach (var line in File.ReadLines("/proc/self/status"))
            if (line.StartsWith("VmRSS:"))
                return long.Parse(line.Split(' ', StringSplitOptions.RemoveEmptyEntries)[1]);
    }
    catch (IOException) { }
    catch (UnauthorizedAccessException) { }
    return 0;
}
