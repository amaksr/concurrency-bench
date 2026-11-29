// Сценарий 04 на Kotlin, только часть flight (в части hits Kotlin ничем не отличается от Java:
// тот же ConcurrentHashMap на той же JVM).
//
// По корутине на запрос на Dispatchers.Default. В ConcurrentHashMap лежит Deferred: computeIfAbsent
// только создаёт ленивый async (start = LAZY) — это мгновенно, блокировка бакета не держится на время
// загрузки. Загрузку запускает первый await, остальные ждут тот же Deferred.
import kotlinx.coroutines.CoroutineStart
import kotlinx.coroutines.Deferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.async
import kotlinx.coroutines.awaitAll
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.delay
import kotlinx.coroutines.runBlocking
import java.lang.management.ManagementFactory
import java.util.Locale
import java.util.concurrent.ConcurrentHashMap
import java.util.concurrent.atomic.AtomicLong
import kotlin.system.exitProcess

fun mix(x0: Int): Int {
    var x = x0
    x = x xor (x ushr 16)
    x *= 0x7feb352d
    x = x xor (x ushr 15)
    x *= 0x846ca68b.toInt()
    x = x xor (x ushr 16)
    return x
}

fun value(k: Int): Int = mix(k xor 0xA5A5A5A5.toInt())

fun cpuNs(): Long =
    (ManagementFactory.getOperatingSystemMXBean() as com.sun.management.OperatingSystemMXBean).processCpuTime

fun arg(args: Array<String>, name: String, def: String): String {
    val i = args.indexOf(name)
    return if (i >= 0 && i + 1 < args.size) args[i + 1] else def
}

fun main(args: Array<String>) {
    if (arg(args, "--part", "flight") != "flight") {
        System.err.println("kotlin: только --part flight")
        exitProcess(2)
    }
    val requests = arg(args, "--requests", "10000").toInt()
    val keys = arg(args, "--keys", "100").toInt()
    val loadMs = arg(args, "--load-ms", "100").toLong()
    val loads = AtomicLong()
    val cache = ConcurrentHashMap<Int, Deferred<Int>>()

    val cpu0 = cpuNs()
    val t0 = System.nanoTime()
    val results = runBlocking(Dispatchers.Default) {
        coroutineScope {
            val scope = this
            (0 until requests).map { j ->
                async {
                    val key = j % keys
                    cache.computeIfAbsent(key) { k ->
                        scope.async(start = CoroutineStart.LAZY) {
                            loads.incrementAndGet()
                            delay(loadMs)
                            value(k)
                        }
                    }.await()
                }
            }.awaitAll()
        }
    }
    val computeMs = (System.nanoTime() - t0) / 1e6
    val cpuMs = (cpuNs() - cpu0) / 1e6

    var ok = 0
    var sum = 0
    results.forEachIndexed { j, v ->
        if (v == value(j % keys)) ok++
        sum += v
    }
    println(
        String.format(
            Locale.ROOT,
            "{\"lang\":\"kotlin\",\"part\":\"flight\",\"requests\":%d,\"keys\":%d,\"load_ms\":%d,\"workers\":%d," +
                "\"loads\":%d,\"ok\":%d,\"checksum\":%d,\"status\":\"%s\",\"compute_ms\":%.3f,\"phase_cpu_ms\":%.1f}",
            requests, keys, loadMs, Runtime.getRuntime().availableProcessors(), loads.get(), ok,
            Integer.toUnsignedLong(sum), if (ok == requests) "ok" else "failed", computeMs, cpuMs,
        )
    )
    exitProcess(if (ok == requests) 0 else 1)
}
