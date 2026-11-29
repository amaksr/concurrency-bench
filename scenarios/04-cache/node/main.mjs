// Сценарий 04 на Node.js: общий кэш.
//
//   --part hits    один поток: Map нельзя разделить между worker_threads — у каждого изолята своя куча,
//                  общей бывает только SharedArrayBuffer (байты, а не объекты). Поэтому workers = 1 при
//                  любом числе ядер: это и есть результат.
//   --part flight  Map ключ -> промис загрузки. Event loop однопоточный: между проверкой и записью нет
//                  await, и второй запрос того же ключа видит уже положенный промис.
function mix(x) {
  x ^= x >>> 16;
  x = Math.imul(x, 0x7feb352d);
  x ^= x >>> 15;
  x = Math.imul(x, 0x846ca68b);
  x ^= x >>> 16;
  return x >>> 0;
}
const val = (k) => mix(k ^ 0xa5a5a5a5);

const arg = (name, def) => {
  const i = process.argv.indexOf(name);
  return i > 0 ? process.argv[i + 1] : def;
};

function hits() {
  const ops = Number(arg("--ops", 20_000_000)), keys = Number(arg("--keys", 100_000));
  const writePct = Number(arg("--write-pct", 5)), hotN = Math.floor(keys / 100);
  const cache = new Map();
  for (let k = 0; k < keys; k++) cache.set(k, val(k));

  const cpu0 = process.cpuUsage();
  const t0 = performance.now();
  let sum = 0, reads = 0, writes = 0, missing = 0;
  for (let i = 0; i < ops; i++) {
    const h = mix(i + 1);
    const g = mix(h ^ 0x9e3779b9);
    const key = (h >>> 8) % 100 < 80 ? g % hotN : g % keys;
    if (h % 100 < writePct) {
      cache.set(key, val(key));
      writes++;
    } else {
      const v = cache.get(key);
      if (v === undefined) missing++;
      else {
        sum = (sum + v) >>> 0;
        reads++;
      }
    }
  }
  const computeMs = performance.now() - t0;
  const cpu = process.cpuUsage(cpu0);
  return {
    lang: "node", part: "hits", ops, keys, write_pct: writePct, workers: 1, reads, writes, missing,
    checksum: sum, status: missing === 0 ? "ok" : "failed", compute_ms: +computeMs.toFixed(3),
    phase_cpu_ms: +((cpu.user + cpu.system) / 1000).toFixed(1),
  };
}

async function flight() {
  const requests = Number(arg("--requests", 10_000)), keys = Number(arg("--keys", 100));
  const loadMs = Number(arg("--load-ms", 100));
  const cache = new Map();
  let loads = 0;
  const load = async (k) => {
    loads++;
    await new Promise((r) => setTimeout(r, loadMs));
    return val(k);
  };
  const get = (k) => {
    let p = cache.get(k);
    if (p === undefined) {
      p = load(k);
      cache.set(k, p);
    }
    return p;
  };

  const cpu0 = process.cpuUsage();
  const t0 = performance.now();
  const results = await Promise.all(Array.from({ length: requests }, async (_, j) => get(j % keys)));
  const computeMs = performance.now() - t0;
  const cpu = process.cpuUsage(cpu0);

  let ok = 0, sum = 0;
  results.forEach((v, j) => {
    if (v === val(j % keys)) ok++;
    sum = (sum + v) >>> 0;
  });
  return {
    lang: "node", part: "flight", requests, keys, load_ms: loadMs, workers: 1, loads, ok, checksum: sum,
    status: ok === requests ? "ok" : "failed", compute_ms: +computeMs.toFixed(3),
    phase_cpu_ms: +((cpu.user + cpu.system) / 1000).toFixed(1),
  };
}

const out = arg("--part", "hits") === "flight" ? await flight() : hits();
console.log(JSON.stringify(out));
process.exitCode = out.status === "ok" ? 0 : 1;
