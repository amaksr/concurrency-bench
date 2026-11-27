// Сценарий 02 на Kotlin: N корутин ждут общий CompletableDeferred.
//
// Корутина — stackless: компилятор превращает suspend-функцию в машину состояний, а приостановленная
// корутина — это объект-продолжение в куче. Та же JVM и тот же GC, что у Java с virtual threads.
import kotlinx.coroutines.CompletableDeferred
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.future.await
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import java.io.File
import java.lang.management.ManagementFactory
import java.util.Locale
import java.util.concurrent.CompletableFuture
import java.util.concurrent.atomic.AtomicInteger
import kotlin.system.exitProcess

private fun rssKb(): Long = runCatching {
    File("/proc/self/status").readLines().first { it.startsWith("VmRSS:") }.split(Regex("\\s+"))[1].toLong()
}.getOrDefault(0)

private fun cpuNs(): Long =
    (ManagementFactory.getOperatingSystemMXBean() as com.sun.management.OperatingSystemMXBean).processCpuTime

fun main(args: Array<String>) {
    val opts = args.toList().chunked(2).filter { it.size == 2 }.associate { it[0] to it[1] }
    val n = opts["--n"]?.toInt() ?: 100_000
    // --gate future — контроль к Java: корутины ждут тот же java.util.concurrent.CompletableFuture,
    // на котором в Java-варианте java-future паркуются virtual threads (await() из kotlinx.coroutines.future).
    val futureGate = opts["--gate"] == "future"
    val gateFuture = CompletableFuture<Unit>()

    val parked = AtomicInteger()
    val done = AtomicInteger()
    val allParked = CompletableDeferred<Unit>()
    val gate = CompletableDeferred<Unit>()

    // Dispatchers.Default — пул по числу ядер, как планировщик virtual threads у Java.
    val out = runBlocking(Dispatchers.Default) {
        val rssBase = rssKb()
        val cpu0 = cpuNs()
        val t0 = System.nanoTime()
        var spawnNs = 0L
        var rssParked = 0L
        var t1 = 0L
        coroutineScope {
            repeat(n) {
                launch {
                    if (parked.incrementAndGet() == n) allParked.complete(Unit)
                    if (futureGate) gateFuture.await() else gate.await()
                    done.incrementAndGet()
                }
            }
            allParked.await()
            spawnNs = System.nanoTime() - t0
            rssParked = rssKb()
            t1 = System.nanoTime()
            gate.complete(Unit)
            gateFuture.complete(Unit)
        } // coroutineScope ждёт всех детей
        val releaseNs = System.nanoTime() - t1
        String.format(
            Locale.ROOT,
            "{\"lang\":\"%s\",\"n\":%d,\"ok\":%d,\"status\":\"%s\",\"spawn_ms\":%.3f,\"release_ms\":%.3f," +
                "\"rss_base_kb\":%d,\"rss_parked_kb\":%d,\"phase_cpu_ms\":%.1f}",
            if (futureGate) "kotlin-future" else "kotlin", n, done.get(), if (done.get() == n) "ok" else "failed",
            spawnNs / 1e6, releaseNs / 1e6,
            rssBase, rssParked, (cpuNs() - cpu0) / 1e6
        )
    }
    println(out)
    exitProcess(if (done.get() == n) 0 else 1)
}
