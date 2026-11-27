// Сценарий 02 на Node.js: N async-функций ждут общий промис.
//
// Один поток JS + event loop. Приостановленная async-функция — объект-генератор с сохранённым
// фреймом в куче V8 плюс реакция на промисе. Вызов async-функции выполняет её синхронно
// до первого await; затем Promise.all.
import { readFileSync } from "node:fs";

function rssKb() {
  try {
    const line = readFileSync("/proc/self/status", "utf8").split("\n").find((l) => l.startsWith("VmRSS:"));
    return Number(line.split(/\s+/)[1]);
  } catch {
    return 0;
  }
}

const argv = process.argv.slice(2);
const i = argv.indexOf("--n");
const n = i >= 0 ? Number(argv[i + 1]) : 100_000;

let parked = 0;
let done = 0;
let signalParked;
const allParked = new Promise((r) => (signalParked = r));
let openGate;
const gate = new Promise((r) => (openGate = r));

async function worker() {
  if (++parked === n) signalParked();
  await gate;
  done++;
}

const rssBase = rssKb();
const cpu0 = process.cpuUsage();
const t0 = performance.now();

const tasks = new Array(n);
for (let k = 0; k < n; k++) tasks[k] = worker();
await allParked;
const spawnMs = performance.now() - t0;
const rssParked = rssKb();

const t1 = performance.now();
openGate();
await Promise.all(tasks);
const releaseMs = performance.now() - t1;
const cpu = process.cpuUsage(cpu0);

const status = done === n ? "ok" : "failed";
console.log(JSON.stringify({
  lang: "node", n, ok: done, status,
  spawn_ms: +spawnMs.toFixed(3), release_ms: +releaseMs.toFixed(3),
  rss_base_kb: rssBase, rss_parked_kb: rssParked,
  phase_cpu_ms: +((cpu.user + cpu.system) / 1000).toFixed(1),
}));
process.exit(status === "ok" ? 0 : 1);
