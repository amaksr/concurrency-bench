// Fan-out на C#: Parallel.ForEachAsync + CancellationToken, один HttpClient на процесс.
//
// --warmup-n K   сначала прогнать K запросов (прогрев tiered JIT и пула соединений), мерить второй проход.
//
// Модель: async/await на многопоточном пуле потоков. ForEachAsync держит не больше
// MaxDegreeOfParallelism рабочих задач (lazy): каждая берёт следующий i, когда закончила предыдущий.
using System.Diagnostics;
using System.Net;
using System.Runtime.CompilerServices;
using System.Text;
using System.Text.Json;

var a = ParseArgs(args);
string baseUrl = a.GetValueOrDefault("url", "http://127.0.0.1:8080");
int n = int.Parse(a.GetValueOrDefault("n", "1000"));
int concurrency = int.Parse(a.GetValueOrDefault("concurrency", "100"));
int timeoutMs = int.Parse(a.GetValueOrDefault("timeout-ms", "30000"));
int failAt = int.Parse(a.GetValueOrDefault("fail-at", "-1"));
int warmupN = int.Parse(a.GetValueOrDefault("warmup-n", "0"));

// Пул keep-alive соединений >= concurrency. Таймаут HttpClient выключен:
// дедлайн общий на всю операцию и приходит через CancellationToken.
using var http = new HttpClient(new SocketsHttpHandler
{
    MaxConnectionsPerServer = concurrency,
    PooledConnectionLifetime = Timeout.InfiniteTimeSpan,
})
{
    Timeout = Timeout.InfiniteTimeSpan,
};

if (warmupN > 0)
{
    var w = await Fanout(http, baseUrl, warmupN, concurrency, 600_000, -1);
    if (w.Status != "ok")
    {
        Console.Error.WriteLine($"warm-up failed: {w.Error}");
        return 2;
    }
}

var cpu0 = Environment.CpuUsage.TotalTime;
var r = await Fanout(http, baseUrl, n, concurrency, timeoutMs, failAt);
double phaseCpuMs = (Environment.CpuUsage.TotalTime - cpu0).TotalMilliseconds;

// Под Native AOT генерация кода в рантайме недоступна — так вариант узнаёт себя сам.
string lang = "csharp" + (RuntimeFeature.IsDynamicCodeSupported ? "" : "-aot") + (warmupN > 0 ? "-warm" : "");

var buf = new MemoryStream();
using (var j = new Utf8JsonWriter(buf))
{
    j.WriteStartObject();
    j.WriteString("lang", lang);
    j.WriteNumber("n", n);
    j.WriteNumber("concurrency", concurrency);
    j.WriteNumber("ok", r.Ok);
    j.WriteString("status", r.Status);
    j.WriteNumber("elapsed_ms", Math.Round(r.ElapsedMs, 3));
    j.WriteNumber("warmup_n", warmupN);
    j.WriteNumber("phase_cpu_ms", Math.Round(phaseCpuMs, 1));
    if (r.Error is not null) j.WriteString("error", r.Error);
    j.WriteEndObject();
}
Console.WriteLine(Encoding.UTF8.GetString(buf.ToArray()));
return r.Status == "ok" ? 0 : 1;


static async Task<Outcome> Fanout(HttpClient http, string baseUrl, int n, int concurrency, int timeoutMs, int failAt)
{
    using var deadline = new CancellationTokenSource(timeoutMs);
    long ok = 0;
    var sw = Stopwatch.StartNew();

    // Первая ошибка в теле отменяет токен ct у всех остальных: запросы в полёте
    // прерываются, новые не стартуют. Дедлайн отменяет всё через ParallelOptions.
    var task = Parallel.ForEachAsync(
        Enumerable.Range(0, n),
        new ParallelOptions { MaxDegreeOfParallelism = concurrency, CancellationToken = deadline.Token },
        async (i, ct) =>
        {
            string path = i == failAt ? "fail" : "item";
            await Fetch(http, $"{baseUrl}/{path}/{i}", i, ct);
            Interlocked.Increment(ref ok);
        });

    try { await task; } catch { /* разбираем ниже по состоянию task */ }
    double elapsed = sw.Elapsed.TotalMilliseconds;

    if (task.IsCompletedSuccessfully) return new(ok, "ok", elapsed, null);
    if (deadline.IsCancellationRequested) return new(ok, "timeout", elapsed, "deadline exceeded");
    // Среди исключений будут и отменённые соседи — показываем исходную ошибку.
    var err = task.Exception?.InnerExceptions.FirstOrDefault(e => e is not OperationCanceledException)
              ?? task.Exception?.InnerException;
    return new(ok, "failed", elapsed, err?.Message ?? "unknown error");
}

static async Task Fetch(HttpClient http, string url, int id, CancellationToken ct)
{
    using var resp = await http.GetAsync(url, HttpCompletionOption.ResponseHeadersRead, ct);
    if (resp.StatusCode != HttpStatusCode.OK)
        throw new HttpRequestException($"item {id}: HTTP {(int)resp.StatusCode}");
    await using var body = await resp.Content.ReadAsStreamAsync(ct);
    using var doc = await JsonDocument.ParseAsync(body, cancellationToken: ct);
    int got = doc.RootElement.GetProperty("id").GetInt32();
    if (got != id)
        throw new InvalidDataException($"item {id}: got id {got}");
}

static Dictionary<string, string> ParseArgs(string[] args)
{
    var d = new Dictionary<string, string>();
    for (int i = 0; i + 1 < args.Length; i += 2)
        d[args[i].TrimStart('-')] = args[i + 1];
    return d;
}

record Outcome(long Ok, string Status, double ElapsedMs, string? Error);
