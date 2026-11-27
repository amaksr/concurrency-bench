// Fan-out на Node.js: один поток, event loop (libuv), async/await + пул воркеров.
//
// Два HTTP-клиента на одном и том же пуле соединений undici, чтобы отделить
// стоимость модели (event loop) от стоимости API клиента:
//   --http fetch    fetch() — тот же undici, что встроен в Node, плюс Web Streams и Response;
//   --http undici   undici.request() — низкоуровневый API без обёрток WHATWG;
//   --http http     встроенный модуль node:http с keep-alive Agent — классический клиент Node.
// --warmup-n K     сначала прогнать K запросов (прогрев V8 и пула соединений), мерить второй проход.
//
// Модель лимита — lazy: concurrency воркеров берут следующий i из общего счётчика,
// когда закончили предыдущий. Гонок нет: весь JS выполняется в одном потоке.
//
// Запуск: node main.mjs --http fetch --n 1000 --concurrency 100

import { Agent as HttpAgent, get as httpGet } from "node:http";
import { Agent, fetch, request } from "undici";

const a = parseArgs(process.argv.slice(2));
const baseUrl = a.url ?? "http://127.0.0.1:8080";
const n = Number(a.n ?? 1000);
const concurrency = Number(a.concurrency ?? 100);
const timeoutMs = Number(a["timeout-ms"] ?? 30000);
const failAt = Number(a["fail-at"] ?? -1);
const http = a.http ?? "fetch";
const warmupN = Number(a["warmup-n"] ?? 0);

// Без явного connections undici не ограничивает число соединений к хосту:
// при старте все воркеры откроют по своему сокету, а следующие запросы могут
// открыть ещё — та же гонка, что у Go без MaxConnsPerHost.
//
// Pool в undici ищет свободное соединение линейным перебором, поэтому цена запроса
// растёт с числом соединений: при 10 000 это треть CPU клиента. Это свойство
// библиотеки, не event loop, — для сравнения есть --http http.
const dispatcher = new Agent({ connections: concurrency, pipelining: 1 });
const httpAgent = new HttpAgent({ keepAlive: true, maxSockets: concurrency });

async function fetchFetch(url, id, signal) {
  const res = await fetch(url, { dispatcher, signal });
  if (res.status !== 200) {
    await res.body?.cancel();
    throw new Error(`item ${id}: HTTP ${res.status}`);
  }
  check(await res.json(), id);
}

async function fetchUndici(url, id, signal) {
  const { statusCode, body } = await request(url, { dispatcher, signal });
  if (statusCode !== 200) {
    await body.dump();
    throw new Error(`item ${id}: HTTP ${statusCode}`);
  }
  check(await body.json(), id);
}

// Встроенный модуль http: keep-alive Agent, свободный сокет берётся из стека за O(1).
function fetchHttp(url, id, signal) {
  return new Promise((resolve, reject) => {
    const req = httpGet(url, { agent: httpAgent, signal }, (res) => {
      if (res.statusCode !== 200) {
        res.resume();
        reject(new Error(`item ${id}: HTTP ${res.statusCode}`));
        return;
      }
      const chunks = [];
      res.on("data", (c) => chunks.push(c));
      res.on("error", reject);
      res.on("end", () => {
        try {
          check(JSON.parse(Buffer.concat(chunks)), id);
          resolve();
        } catch (e) {
          reject(e);
        }
      });
    });
    req.on("error", reject);
  });
}

function check(doc, id) {
  if (doc?.id !== id) throw new Error(`item ${id}: got id ${doc?.id}`);
}

const fetchOne = { fetch: fetchFetch, undici: fetchUndici, http: fetchHttp }[http];
if (!fetchOne) throw new Error(`unknown --http ${http}`);

async function fanout(n, concurrency, timeoutMs, failAt) {
  // У каждого воркера свой AbortController: запрос вешает слушатель только на сигнал
  // своего воркера. С одним общим сигналом на 10 000 запросов в полёте добавление
  // и снятие слушателя линейны по их числу — это съедало треть CPU клиента.
  // Первая ошибка или дедлайн отменяют все контроллеры разом.
  const workers = Math.min(concurrency, n);
  const ctrls = Array.from({ length: workers }, () => new AbortController());
  let stopped = null; // причина остановки: ошибка или дедлайн
  const stop = (reason) => {
    if (stopped) return;
    stopped = reason;
    for (const c of ctrls) c.abort(reason);
  };
  const timer = setTimeout(() => stop(new Error("deadline exceeded")), timeoutMs);
  let next = 0;
  let ok = 0;
  let failed = false;
  const start = performance.now();

  async function worker(signal) {
    while (!stopped) {
      const i = next++;
      if (i >= n) return;
      const path = i === failAt ? "fail" : "item";
      try {
        await fetchOne(`${baseUrl}/${path}/${i}`, i, signal);
        ok++;
      } catch (e) {
        if (!stopped) {
          failed = true;
          stop(e);
        }
        return;
      }
    }
  }

  await Promise.all(ctrls.map((c) => worker(c.signal)));
  const elapsedMs = performance.now() - start;
  clearTimeout(timer);

  if (failed) return { ok, status: "failed", elapsedMs, error: String(stopped.message ?? stopped) };
  if (stopped) return { ok, status: "timeout", elapsedMs, error: "deadline exceeded" };
  return { ok, status: "ok", elapsedMs, error: null };
}

if (warmupN > 0) {
  const w = await fanout(warmupN, concurrency, 600_000, -1);
  if (w.status !== "ok") {
    console.error(`warm-up failed: ${w.error}`);
    process.exit(2);
  }
}

const cpu0 = process.cpuUsage();
const r = await fanout(n, concurrency, timeoutMs, failAt);
const cpu = process.cpuUsage(cpu0);

const out = {
  lang: "node" + (http === "fetch" ? "" : `-${http}`) + (warmupN > 0 ? "-warm" : ""),
  n,
  concurrency,
  ok: r.ok,
  status: r.status,
  elapsed_ms: Math.round(r.elapsedMs * 1000) / 1000,
  warmup_n: warmupN,
  phase_cpu_ms: Math.round((cpu.user + cpu.system) / 100) / 10,
};
if (r.error) out.error = r.error;
console.log(JSON.stringify(out));
process.exit(r.status === "ok" ? 0 : 1);

function parseArgs(argv) {
  const m = {};
  for (let i = 0; i + 1 < argv.length; i += 2) m[argv[i].replace(/^--/, "")] = argv[i + 1];
  return m;
}
