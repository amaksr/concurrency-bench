// Сценарий 04 на Java: общий кэш.
//
//   --part hits                 ConcurrentHashMap<Integer, Integer>, по платформенному потоку на ядро.
//   --part flight               по virtual thread на запрос, cache.computeIfAbsent(key, k -> load(k)):
//                               так пишут чаще всего. Загрузка идёт внутри computeIfAbsent — под блокировкой
//                               бакета, которую на это время не может взять ни соседний ключ, ни перестройка таблицы.
//   --part flight --mode future computeIfAbsent только кладёт CompletableFuture, загрузка — вне блокировки
//                               (supplyAsync на virtual thread), ждущие ключа ждут один future.
import java.lang.management.ManagementFactory;
import java.util.ArrayList;
import java.util.Locale;
import java.util.concurrent.CompletableFuture;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicLong;

public class Main {
    static int mix(int x) {
        x ^= x >>> 16;
        x *= 0x7feb352d;
        x ^= x >>> 15;
        x *= 0x846ca68b;
        x ^= x >>> 16;
        return x;
    }

    static int val(int k) {
        return mix(k ^ 0xA5A5A5A5);
    }

    static long cpuNs() {
        return ((com.sun.management.OperatingSystemMXBean) ManagementFactory.getOperatingSystemMXBean())
                .getProcessCpuTime();
    }

    static String arg(String[] args, String name, String def) {
        for (int i = 0; i + 1 < args.length; i++) if (args[i].equals(name)) return args[i + 1];
        return def;
    }

    // {сумма, чтений, записей, промахов}; ключи и значения — беззнаковые 32 бита в int.
    static long[] runRange(ConcurrentHashMap<Integer, Integer> c, long lo, long hi, int keys, int writePct) {
        int sum = 0;
        long reads = 0, writes = 0, missing = 0;
        int hotN = keys / 100;
        for (long i = lo; i < hi; i++) {
            int h = mix((int) (i + 1));
            int g = mix(h ^ 0x9E3779B9);
            int key = Integer.remainderUnsigned(h >>> 8, 100) < 80
                    ? Integer.remainderUnsigned(g, hotN) : Integer.remainderUnsigned(g, keys);
            if (Integer.remainderUnsigned(h, 100) < writePct) {
                c.put(key, val(key));
                writes++;
            } else {
                Integer v = c.get(key);
                if (v == null) missing++;
                else {
                    sum += v;
                    reads++;
                }
            }
        }
        return new long[]{Integer.toUnsignedLong(sum), reads, writes, missing};
    }

    static String hits(String[] args) throws Exception {
        long ops = Long.parseLong(arg(args, "--ops", "20000000"));
        int keys = Integer.parseInt(arg(args, "--keys", "100000"));
        int writePct = Integer.parseInt(arg(args, "--write-pct", "5"));
        var c = new ConcurrentHashMap<Integer, Integer>(keys * 2);
        for (int k = 0; k < keys; k++) c.put(k, val(k));
        int workers = Runtime.getRuntime().availableProcessors();

        long cpu0 = cpuNs();
        long t0 = System.nanoTime();
        var parts = new long[workers][];
        var threads = new ArrayList<Thread>();
        for (int w = 0; w < workers; w++) {
            int ww = w;
            threads.add(Thread.ofPlatform().start(() ->
                    parts[ww] = runRange(c, ww * ops / workers, (ww + 1) * ops / workers, keys, writePct)));
        }
        for (var t : threads) t.join();
        double computeMs = (System.nanoTime() - t0) / 1e6;
        double cpuMs = (cpuNs() - cpu0) / 1e6;

        long sum = 0, reads = 0, writes = 0, missing = 0;
        for (var p : parts) {
            sum += p[0];
            reads += p[1];
            writes += p[2];
            missing += p[3];
        }
        return String.format(Locale.ROOT,
                "{\"lang\":\"java\",\"part\":\"hits\",\"ops\":%d,\"keys\":%d,\"write_pct\":%d,\"workers\":%d,"
                        + "\"reads\":%d,\"writes\":%d,\"missing\":%d,\"checksum\":%d,\"status\":\"%s\","
                        + "\"compute_ms\":%.3f,\"phase_cpu_ms\":%.1f}",
                ops, keys, writePct, workers, reads, writes, missing, sum & 0xFFFFFFFFL,
                missing == 0 ? "ok" : "failed", computeMs, cpuMs);
    }

    static String flight(String[] args) throws Exception {
        int requests = Integer.parseInt(arg(args, "--requests", "10000"));
        int keys = Integer.parseInt(arg(args, "--keys", "100"));
        int loadMs = Integer.parseInt(arg(args, "--load-ms", "100"));
        boolean future = arg(args, "--mode", "compute").equals("future");
        var loads = new AtomicLong();
        var plain = new ConcurrentHashMap<Integer, Integer>();
        var futures = new ConcurrentHashMap<Integer, CompletableFuture<Integer>>();

        long cpu0 = cpuNs();
        long t0 = System.nanoTime();
        var results = new int[requests];
        try (ExecutorService ex = Executors.newVirtualThreadPerTaskExecutor()) {
            java.util.function.IntFunction<Integer> load = k -> {
                loads.incrementAndGet();
                try {
                    Thread.sleep(loadMs);
                } catch (InterruptedException e) {
                    throw new RuntimeException(e);
                }
                return val(k);
            };
            var tasks = new ArrayList<Future<?>>(requests);
            for (int j = 0; j < requests; j++) {
                int jj = j;
                int key = j % keys;
                tasks.add(ex.submit(() -> {
                    results[jj] = future
                            ? futures.computeIfAbsent(key, k -> CompletableFuture.supplyAsync(() -> load.apply(k), ex)).join()
                            : plain.computeIfAbsent(key, load::apply);
                }));
            }
            for (var t : tasks) t.get();
        }
        double computeMs = (System.nanoTime() - t0) / 1e6;
        double cpuMs = (cpuNs() - cpu0) / 1e6;

        int ok = 0, sum = 0;
        for (int j = 0; j < requests; j++) {
            if (results[j] == val(j % keys)) ok++;
            sum += results[j];
        }
        return String.format(Locale.ROOT,
                "{\"lang\":\"%s\",\"part\":\"flight\",\"requests\":%d,\"keys\":%d,\"load_ms\":%d,\"workers\":%d,"
                        + "\"loads\":%d,\"ok\":%d,\"checksum\":%d,\"status\":\"%s\",\"compute_ms\":%.3f,"
                        + "\"phase_cpu_ms\":%.1f}",
                future ? "java-future" : "java", requests, keys, loadMs, Runtime.getRuntime().availableProcessors(),
                loads.get(), ok, Integer.toUnsignedLong(sum), ok == requests ? "ok" : "failed", computeMs, cpuMs);
    }

    public static void main(String[] args) throws Exception {
        String out = arg(args, "--part", "hits").equals("flight") ? flight(args) : hits(args);
        System.out.println(out);
        System.exit(out.contains("\"status\":\"ok\"") ? 0 : 1);
    }
}
