// Fan-out на Kotlin: корутины + structured concurrency (coroutineScope) + Semaphore.
//
// Два HTTP-клиента:
//   --http jdk    java.net.http.HttpClient.sendAsync() + await() — тот же клиент, что у Java-варианта.
//                 JVM, JIT, GC и клиент общие, отличается только модель: корутины (машины состояний,
//                 которые генерирует компилятор) против virtual threads (стек целиком).
//   --http ktor   Ktor client, движок CIO — идиоматичный стек Kotlin, корутины до сокета.
// --keep-alive 0  только для ktor: оставить CIO по умолчанию (новое соединение на каждый запрос).
// --warmup-n K    сначала прогнать K запросов (прогрев JIT и пула соединений), мерить второй проход.
//
// Модель лимита — lazy, как errgroup.SetLimit у Go: родитель берёт разрешение семафора
// и только потом запускает корутину. Eager-вариант (сразу N корутин, withPermit внутри,
// как у Java) здесь протекал: отмена scope обходит N детей по одной, и пока она идёт,
// освобождённые разрешения на других ядрах достаются ещё не отменённым корутинам —
// после ошибки на сервер уходили сотни лишних запросов. Проверка корректности это ловит.
//
// Сборка: mvn -q package dependency:copy-dependencies -DoutputDirectory=target/lib
// Запуск: java -cp "target/classes:target/lib/*" MainKt --http jdk --n 1000 --concurrency 100

import io.ktor.client.HttpClient as KtorClient
import io.ktor.client.engine.cio.CIO
import io.ktor.client.engine.cio.endpoint
import io.ktor.client.request.get
import io.ktor.client.statement.bodyAsText
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.TimeoutCancellationException
import kotlinx.coroutines.coroutineScope
import kotlinx.coroutines.currentCoroutineContext
import kotlinx.coroutines.ensureActive
import kotlinx.coroutines.launch
import kotlinx.coroutines.runBlocking
import kotlinx.coroutines.suspendCancellableCoroutine
import kotlinx.coroutines.sync.Semaphore
import kotlinx.coroutines.withTimeout
import java.lang.management.ManagementFactory
import java.net.URI
import java.net.http.HttpClient
import java.net.http.HttpRequest
import java.net.http.HttpResponse
import java.util.Locale
import java.util.concurrent.CompletableFuture
import java.util.concurrent.CompletionException
import java.util.concurrent.atomic.AtomicLong
import kotlin.coroutines.resume
import kotlin.coroutines.resumeWithException
import kotlin.system.exitProcess

// Ответ сервера фиксированный — {"id":N}; как и в Java-варианте, хватает регулярки.
private val ID = Regex("\"id\"\\s*:\\s*(\\d+)")

private fun check(status: Int, body: String, id: Int) {
    if (status != 200) throw IllegalStateException("item $id: HTTP $status")
    val got = ID.find(body)?.groupValues?.get(1)?.toInt()
    if (got != id) throw IllegalStateException("item $id: bad body $body")
}

interface Fetcher : AutoCloseable {
    suspend fun fetch(url: String, id: Int)
}

class JdkFetcher : Fetcher {
    // HTTP/1.1 явно: иначе клиент пытается апгрейдиться до HTTP/2 (h2c).
    private val client = HttpClient.newBuilder().version(HttpClient.Version.HTTP_1_1).build()

    // Две ловушки отмены (первую поймала проверка корректности: cancelled = 0, max_inflight > лимита):
    // 1. future.await() из kotlinx при отмене корутины вызывает cancel(false), а JDK-клиент
    //    обрывает обмен только на cancel(true) — запрос оставался висеть на сокете.
    //    Поэтому свой awaitOrAbort() с invokeOnCancellation { cancel(true) }.
    // 2. sendAsync — обычная функция, не suspend, и отмену сама не проверяет:
    //    ensureActive() перед отправкой не даёт уже отменённой корутине послать запрос.
    override suspend fun fetch(url: String, id: Int) {
        currentCoroutineContext().ensureActive()
        val resp = client.sendAsync(
            HttpRequest.newBuilder(URI.create(url)).GET().build(), HttpResponse.BodyHandlers.ofString()
        ).awaitOrAbort()
        check(resp.statusCode(), resp.body(), id)
    }

    override fun close() = client.close()
}

private suspend fun <T> CompletableFuture<T>.awaitOrAbort(): T = suspendCancellableCoroutine { cont ->
    whenComplete { value, error ->
        if (error == null) cont.resume(value)
        else cont.resumeWithException((error as? CompletionException)?.cause ?: error)
    }
    cont.invokeOnCancellation { cancel(true) }
}

class KtorFetcher(concurrency: Int, keepAlive: Boolean) : Fetcher {
    // У CIO по умолчанию 1000 соединений на клиент и 100 на адрес, и 15 с requestTimeout —
    // всё задаём явно: пул >= concurrency, дедлайн общий на операцию.
    //
    // Главная ловушка: с pipelining = false (по умолчанию) CIO на каждый запрос открывает
    // отдельное соединение с "Connection: close" — keep-alive нет вовсе, 100K запросов =
    // 100K TCP-соединений. pipelining = true включает пул keep-alive соединений, а
    // pipelineMaxSize = 1 оставляет один запрос на соединение (без конвейера HTTP/1.1).
    private val client = KtorClient(CIO) {
        expectSuccess = false
        engine {
            maxConnectionsCount = concurrency
            requestTimeout = 0
            pipelining = keepAlive
            endpoint {
                maxConnectionsPerRoute = concurrency
                connectAttempts = 1
                pipelineMaxSize = 1
            }
        }
    }

    override suspend fun fetch(url: String, id: Int) {
        val resp = client.get(url)
        check(resp.status.value, resp.bodyAsText(), id)
    }

    override fun close() = client.close()
}

data class Outcome(val ok: Long, val status: String, val error: String?, val elapsedMs: Double)

suspend fun fanout(fetcher: Fetcher, base: String, n: Int, concurrency: Int, timeoutMs: Long, failAt: Int): Outcome {
    val limit = Semaphore(concurrency)
    val ok = AtomicLong()
    val start = System.nanoTime()
    fun elapsed() = (System.nanoTime() - start) / 1_000_000.0

    return try {
        // Первая ошибка в любой дочерней корутине отменяет coroutineScope целиком:
        // запросы в полёте прерываются, цикл на acquire() останавливается.
        withTimeout(timeoutMs) {
            coroutineScope {
                for (i in 0 until n) {
                    limit.acquire()
                    ensureActive() // acquire() без ожидания не проверяет отмену
                    val url = base + (if (i == failAt) "/fail/" else "/item/") + i
                    launch {
                        try {
                            fetcher.fetch(url, i)
                            ok.incrementAndGet()
                        } finally {
                            limit.release()
                        }
                    }
                }
            }
        }
        Outcome(ok.get(), "ok", null, elapsed())
    } catch (e: TimeoutCancellationException) {
        Outcome(ok.get(), "timeout", "deadline exceeded", elapsed())
    } catch (e: Exception) {
        Outcome(ok.get(), "failed", e.toString(), elapsed())
    }
}

private fun processCpuNanos(): Long =
    (ManagementFactory.getOperatingSystemMXBean() as com.sun.management.OperatingSystemMXBean).processCpuTime

fun main(args: Array<String>) {
    val a = args.toList().chunked(2).filter { it.size == 2 }.associate { (k, v) -> k.removePrefix("--") to v }
    val base = a["url"] ?: "http://127.0.0.1:8080"
    val n = (a["n"] ?: "1000").toInt()
    val concurrency = (a["concurrency"] ?: "100").toInt()
    val timeoutMs = (a["timeout-ms"] ?: "30000").toLong()
    val failAt = (a["fail-at"] ?: "-1").toInt()
    val http = a["http"] ?: "jdk"
    val warmupN = (a["warmup-n"] ?: "0").toInt()
    // --keep-alive 0 — поведение CIO по умолчанию (соединение на запрос), для сравнения.
    val keepAlive = (a["keep-alive"] ?: "1") != "0"

    // Dispatchers.Default — пул по числу ядер, как планировщик virtual threads у Java.
    val (out, phaseCpuNs) = runBlocking(Dispatchers.Default) {
        (if (http == "ktor") KtorFetcher(concurrency, keepAlive) else JdkFetcher()).use { fetcher ->
            if (warmupN > 0) {
                val w = fanout(fetcher, base, warmupN, concurrency, 600_000, -1)
                check(w.status == "ok") { "warm-up failed: ${w.error}" }
            }
            val cpu0 = processCpuNanos()
            val r = fanout(fetcher, base, n, concurrency, timeoutMs, failAt)
            r to processCpuNanos() - cpu0
        }
    }

    val lang = "kotlin" + (if (http == "ktor") "-ktor" else "") + (if (warmupN > 0) "-warm" else "")
    println(
        String.format(
            Locale.ROOT,
            "{\"lang\":\"%s\",\"n\":%d,\"concurrency\":%d,\"ok\":%d,\"status\":\"%s\",\"elapsed_ms\":%.3f," +
                "\"warmup_n\":%d,\"phase_cpu_ms\":%.1f%s}",
            lang, n, concurrency, out.ok, out.status, out.elapsedMs, warmupN, phaseCpuNs / 1e6,
            out.error?.let { ",\"error\":\"" + it.replace("\"", "'") + "\"" } ?: ""
        )
    )
    exitProcess(if (out.status == "ok") 0 else 1)
}
