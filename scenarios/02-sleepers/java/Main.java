// Сценарий 02 на Java: N потоков ждут общий CountDownLatch.
//
//   --threads virtual   (по умолчанию) virtual threads: стек живёт в куче как объекты StackChunk
//                       и растёт по мере надобности; припаркованный поток — это его стек в куче.
//   --threads platform  потоки ОС — базовая линия: тот же код, другая фабрика потоков.
// Задачи создаются через Executors.newThreadPerTaskExecutor; close() ждёт завершения всех.
import java.lang.management.ManagementFactory;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.Locale;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;
import java.util.concurrent.atomic.AtomicInteger;

public class Main {
    static long rssKb() {
        try {
            for (String line : Files.readAllLines(Path.of("/proc/self/status"))) {
                if (line.startsWith("VmRSS:")) return Long.parseLong(line.split("\\s+")[1]);
            }
        } catch (Exception ignored) {
        }
        return 0;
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
        int n = Integer.parseInt(arg(args, "--n", "100000"));
        boolean platform = arg(args, "--threads", "virtual").equals("platform");
        ThreadFactory factory = platform ? Thread.ofPlatform().factory() : Thread.ofVirtual().factory();

        var parked = new AtomicInteger();
        var done = new AtomicInteger();
        var allParked = new CountDownLatch(1);
        var gate = new CountDownLatch(1);
        // --gate future — для сравнения: шлагбаум на CompletableFuture вместо CountDownLatch.
        boolean futureGate = arg(args, "--gate", "latch").equals("future");
        var gateFuture = new java.util.concurrent.CompletableFuture<Void>();

        long rssBase = rssKb();
        long cpu0 = cpuNs();
        long t0 = System.nanoTime();
        long spawnNs = 0, t1 = 0, rssParked = 0;
        String error = null;

        // --spawn thread — для сравнения: голый Thread.start() без executor, завершение через
        // CountDownLatch(n). Executor хранит все свои потоки в ConcurrentHashMap и снимает каждый
        // при завершении — на миллионе потоков это заметная доля CPU.
        boolean raw = arg(args, "--spawn", "executor").equals("thread");
        var finished = new CountDownLatch(n);
        Runnable task = () -> {
            if (parked.incrementAndGet() == n) allParked.countDown();
            if (futureGate) {
                gateFuture.join();
            } else {
                try {
                    gate.await();
                } catch (InterruptedException e) {
                    return;
                }
            }
            done.incrementAndGet();
            if (raw) finished.countDown();
        };

        try (var executor = raw ? null : Executors.newThreadPerTaskExecutor(factory)) {
            try {
                for (int i = 0; i < n; i++) {
                    if (raw) factory.newThread(task).start();
                    else executor.execute(task);
                }
                allParked.await();
                spawnNs = System.nanoTime() - t0;
                rssParked = rssKb();
            } catch (Throwable e) {
                // Потоки ОС кончаются (лимит pids, threads-max, память): OutOfMemoryError
                // "unable to create native thread". Без открытого шлагбаума close() ждал бы вечно.
                error = e.toString();
            } finally {
                t1 = System.nanoTime();
                gate.countDown();
                gateFuture.complete(null);
            }
            if (raw && error == null) finished.await();
        } // close() ждёт завершения всех задач
        long releaseNs = System.nanoTime() - t1;
        double cpuMs = (cpuNs() - cpu0) / 1e6;

        String status = error == null && done.get() == n ? "ok" : "failed";
        System.out.println(String.format(Locale.ROOT,
                "{\"lang\":\"%s\",\"n\":%d,\"ok\":%d,\"status\":\"%s\",\"spawn_ms\":%.3f,\"release_ms\":%.3f,"
                        + "\"rss_base_kb\":%d,\"rss_parked_kb\":%d,\"phase_cpu_ms\":%.1f%s}",
                (platform ? "java-platform" : "java") + (futureGate ? "-future" : ""), n, done.get(), status, spawnNs / 1e6, releaseNs / 1e6,
                rssBase, rssParked, cpuMs,
                error == null ? "" : ",\"error\":\"" + error.replace("\"", "'") + "\""));
        System.exit(status.equals("ok") ? 0 : 1);
    }
}
