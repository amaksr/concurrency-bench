// Сценарий 03 на Java.
//
//   --mode stream  (по умолчанию) IntStream.parallel(): общий ForkJoinPool на availableProcessors() − 1
//                  потоков плюс вызывающий поток, work stealing.
//   --mode vt      по virtual thread на задачу: carrier-потоков столько же, сколько ядер, —
//                  показывает, что VT для вычислений не хуже, но и не лучше пула.
import java.lang.management.ManagementFactory;
import java.util.ArrayList;
import java.util.Locale;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.stream.IntStream;

public class Main {
    static int work(int seed, int iters) {
        int x = seed;
        for (int i = 0; i < iters; i++) {
            x ^= x << 13;
            x ^= x >>> 17;
            x ^= x << 5;
        }
        return x;
    }

    static long cpuNs() {
        return ((com.sun.management.OperatingSystemMXBean) ManagementFactory.getOperatingSystemMXBean())
                .getProcessCpuTime();
    }

    static String arg(String[] args, String name, String def) {
        for (int i = 0; i + 1 < args.length; i++) if (args[i].equals(name)) return args[i + 1];
        return def;
    }

    public static void main(String[] args) throws Exception {
        int tasks = Integer.parseInt(arg(args, "--tasks", "1000"));
        int iters = Integer.parseInt(arg(args, "--iters", "2000000"));
        boolean vt = arg(args, "--mode", "stream").equals("vt");

        long cpu0 = cpuNs();
        long t0 = System.nanoTime();
        int sum = 0, ok = 0;
        if (vt) {
            try (var ex = Executors.newVirtualThreadPerTaskExecutor()) {
                var futures = new ArrayList<Future<Integer>>(tasks);
                for (int i = 0; i < tasks; i++) {
                    int seed = i + 1;
                    futures.add(ex.submit(() -> work(seed, iters)));
                }
                for (var f : futures) {
                    sum ^= f.get();
                    ok++;
                }
            }
        } else {
            int[] r = IntStream.range(0, tasks).parallel().map(i -> work(i + 1, iters)).toArray();
            for (int v : r) sum ^= v;
            ok = r.length;
        }
        double computeMs = (System.nanoTime() - t0) / 1e6;
        double cpuMs = (cpuNs() - cpu0) / 1e6;

        System.out.println(String.format(Locale.ROOT,
                "{\"lang\":\"%s\",\"tasks\":%d,\"iters\":%d,\"workers\":%d,\"ok\":%d,\"status\":\"ok\","
                        + "\"checksum\":%d,\"compute_ms\":%.3f,\"phase_cpu_ms\":%.1f}",
                vt ? "java-vt" : "java", tasks, iters, Runtime.getRuntime().availableProcessors(), ok,
                Integer.toUnsignedLong(sum), computeMs, cpuMs));
    }
}
