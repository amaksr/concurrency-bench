// Fan-out на Java 25: virtual threads + StructuredTaskScope (preview, JEP 505) + Semaphore.
//
// Два HTTP-клиента, чтобы отделить стоимость модели (VT) от стоимости клиента:
//   --http jdk     java.net.http.HttpClient — асинхронный внутри, один SelectorManager-поток на клиент;
//   --http apache  Apache HttpClient 5 classic — блокирующие сокеты, мультиплексирует планировщик VT.
// --warmup-n K     сначала прогнать K запросов (прогрев JIT и пула соединений), мерить второй проход.
//
// Сборка: mvn -q package dependency:copy-dependencies -DoutputDirectory=target/lib
// Запуск: java --enable-preview -cp "target/classes:target/lib/*" Main --http jdk --n 1000 --concurrency 100

import java.lang.management.ManagementFactory;
import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import java.time.Duration;
import java.util.HashMap;
import java.util.Locale;
import java.util.Map;
import java.util.concurrent.Semaphore;
import java.util.concurrent.StructuredTaskScope;
import java.util.concurrent.StructuredTaskScope.Joiner;
import java.util.concurrent.atomic.AtomicLong;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

import org.apache.hc.client5.http.classic.methods.HttpGet;
import org.apache.hc.client5.http.impl.classic.CloseableHttpClient;
import org.apache.hc.client5.http.impl.classic.HttpClients;
import org.apache.hc.client5.http.impl.io.PoolingHttpClientConnectionManagerBuilder;
import org.apache.hc.core5.http.io.entity.EntityUtils;

public class Main {

    // Ответ сервера фиксированный — {"id":N}; тащить JSON-библиотеку ради одного поля незачем.
    private static final Pattern ID = Pattern.compile("\"id\"\\s*:\\s*(\\d+)");

    interface Fetcher extends AutoCloseable {
        void fetch(String url, int id) throws Exception;
    }

    static void check(int status, String body, int id) {
        if (status != 200) {
            throw new IllegalStateException("item " + id + ": HTTP " + status);
        }
        Matcher m = ID.matcher(body);
        if (!m.find() || Integer.parseInt(m.group(1)) != id) {
            throw new IllegalStateException("item " + id + ": bad body " + body);
        }
    }

    static final class JdkFetcher implements Fetcher {
        // HTTP/1.1 явно: иначе клиент пытается апгрейдиться до HTTP/2 (h2c).
        private final HttpClient client = HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1).build();

        public void fetch(String url, int id) throws Exception {
            HttpResponse<String> resp = client.send(
                    HttpRequest.newBuilder(URI.create(url)).GET().build(), HttpResponse.BodyHandlers.ofString());
            check(resp.statusCode(), resp.body(), id);
        }

        public void close() { client.close(); }
    }

    static final class ApacheFetcher implements Fetcher {
        private final CloseableHttpClient client;

        ApacheFetcher(int concurrency) {
            client = HttpClients.custom()
                    .setConnectionManager(PoolingHttpClientConnectionManagerBuilder.create()
                            .setMaxConnTotal(concurrency)
                            .setMaxConnPerRoute(concurrency)
                            .build())
                    .build();
        }

        public void fetch(String url, int id) throws Exception {
            client.execute(new HttpGet(url), resp -> {
                check(resp.getCode(), EntityUtils.toString(resp.getEntity()), id);
                return null;
            });
        }

        public void close() throws Exception { client.close(); }
    }

    record Outcome(long ok, String status, String error, double elapsedMs) {}

    static Outcome fanout(Fetcher fetcher, String base, int n, int concurrency, long timeoutMs, int failAt)
            throws InterruptedException {
        // fair = true: все N потоков созданы сразу (eager), и без честной очереди задача i
        // может получить разрешение последней — тогда ошибка в ней уже нечего отменять.
        // С FIFO задачи стартуют примерно в порядке создания, как у lazy-реализаций.
        Semaphore limit = new Semaphore(concurrency, true);
        AtomicLong ok = new AtomicLong();
        String status = "ok";
        String error = null;
        long start = System.nanoTime();

        // Scope: каждая задача — отдельный virtual thread. Первая ошибка или
        // таймаут — scope прерывает (interrupt) все остальные потоки.
        try (var scope = StructuredTaskScope.open(
                Joiner.<Void>awaitAllSuccessfulOrThrow(),
                cf -> cf.withTimeout(Duration.ofMillis(timeoutMs)))) {
            for (int i = 0; i < n; i++) {
                final int id = i;
                final String url = base + (i == failAt ? "/fail/" : "/item/") + i;
                scope.fork(() -> {
                    limit.acquire();
                    try {
                        fetcher.fetch(url, id);
                        ok.incrementAndGet();
                    } finally {
                        limit.release();
                    }
                    return null;
                });
            }
            scope.join();
        } catch (StructuredTaskScope.TimeoutException e) {
            status = "timeout";
            error = "deadline exceeded";
        } catch (StructuredTaskScope.FailedException e) {
            status = "failed";
            error = e.getCause().toString(); // у ConnectException message бывает null
        }
        return new Outcome(ok.get(), status, error, (System.nanoTime() - start) / 1_000_000.0);
    }

    static long processCpuNanos() {
        return ((com.sun.management.OperatingSystemMXBean) ManagementFactory.getOperatingSystemMXBean())
                .getProcessCpuTime();
    }

    public static void main(String[] args) throws Exception {
        Map<String, String> a = parseArgs(args);
        String base = a.getOrDefault("url", "http://127.0.0.1:8080");
        int n = Integer.parseInt(a.getOrDefault("n", "1000"));
        int concurrency = Integer.parseInt(a.getOrDefault("concurrency", "100"));
        long timeoutMs = Long.parseLong(a.getOrDefault("timeout-ms", "30000"));
        int failAt = Integer.parseInt(a.getOrDefault("fail-at", "-1"));
        String http = a.getOrDefault("http", "jdk");
        int warmupN = Integer.parseInt(a.getOrDefault("warmup-n", "0"));

        Outcome out;
        long phaseCpuNs;
        try (Fetcher fetcher = "apache".equals(http) ? new ApacheFetcher(concurrency) : new JdkFetcher()) {
            if (warmupN > 0) {
                Outcome w = fanout(fetcher, base, warmupN, concurrency, 600_000, -1);
                if (!"ok".equals(w.status())) {
                    throw new IllegalStateException("warm-up failed: " + w.error());
                }
            }
            long cpu0 = processCpuNanos();
            out = fanout(fetcher, base, n, concurrency, timeoutMs, failAt);
            phaseCpuNs = processCpuNanos() - cpu0;
        }

        String lang = "java" + ("apache".equals(http) ? "-apache" : "") + (warmupN > 0 ? "-warm" : "");
        System.out.printf(Locale.ROOT,
                "{\"lang\":\"%s\",\"n\":%d,\"concurrency\":%d,\"ok\":%d,\"status\":\"%s\",\"elapsed_ms\":%.3f,"
                        + "\"warmup_n\":%d,\"phase_cpu_ms\":%.1f%s}%n",
                lang, n, concurrency, out.ok(), out.status(), out.elapsedMs(), warmupN, phaseCpuNs / 1e6,
                out.error() == null ? "" : ",\"error\":\"" + out.error().replace("\"", "'") + "\"");
        System.exit("ok".equals(out.status()) ? 0 : 1);
    }

    private static Map<String, String> parseArgs(String[] args) {
        Map<String, String> m = new HashMap<>();
        for (int i = 0; i + 1 < args.length; i += 2) {
            m.put(args[i].replaceFirst("^--", ""), args[i + 1]);
        }
        return m;
    }
}
