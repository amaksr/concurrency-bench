// Сценарий 03 на Kotlin: по корутине (async) на задачу на Dispatchers.Default —
// пул по числу ядер (но не меньше двух потоков), предназначенный как раз для CPU-работы.
import java.lang.management.ManagementFactory
import java.util.Locale
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.runBlocking

fun work(seed: Int, iters: Int): Int {
    var x = seed
    repeat(iters) {
        x = x xor (x shl 13)
        x = x xor (x ushr 17)
        x = x xor (x shl 5)
    }
    return x
}

fun cpuNs(): Long =
    (ManagementFactory.getOperatingSystemMXBean() as com.sun.management.OperatingSystemMXBean).processCpuTime

fun arg(args: Array<String>, name: String, def: String): String {
    val i = args.indexOf(name)
    return if (i >= 0 && i + 1 < args.size) args[i + 1] else def
}

fun main(args: Array<String>) {
    val tasks = arg(args, "--tasks", "1000").toInt()
    val iters = arg(args, "--iters", "2000000").toInt()

    val cpu0 = cpuNs()
    val t0 = System.nanoTime()
    val results = runBlocking(Dispatchers.Default) {
        (0 until tasks).map { i -> async { work(i + 1, iters) } }.awaitAll()
    }
    val computeMs = (System.nanoTime() - t0) / 1e6
    val cpuMs = (cpuNs() - cpu0) / 1e6
    val sum = results.fold(0) { a, b -> a xor b }

    println(
        String.format(
            Locale.ROOT,
            "{\"lang\":\"kotlin\",\"tasks\":%d,\"iters\":%d,\"workers\":%d,\"ok\":%d,\"status\":\"ok\"," +
                "\"checksum\":%d,\"compute_ms\":%.3f,\"phase_cpu_ms\":%.1f}",
            tasks, iters, Runtime.getRuntime().availableProcessors(), results.size,
            Integer.toUnsignedLong(sum), computeMs, cpuMs,
        )
    )
}
