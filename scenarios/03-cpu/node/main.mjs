// Сценарий 03 на Node.js: worker_threads — по worker'у на ядро (os.availableParallelism()
// учитывает affinity). Event loop однопоточный: async-функции и Promise.all вычисления не
// распараллеливают, для CPU-работы нужны worker'ы — отдельные изоляты V8 со своей кучей.
// Номер следующей задачи worker'ы берут из общего счётчика в SharedArrayBuffer (Atomics.add).
import os from "node:os";
import { Worker, isMainThread, parentPort, workerData } from "node:worker_threads";

function work(seed, iters) {
  let x = seed | 0; // int32: сдвиги и XOR в JS работают над 32 битами
  for (let i = 0; i < iters; i++) {
    x ^= x << 13;
    x ^= x >>> 17;
    x ^= x << 5;
  }
  return x;
}

if (!isMainThread) {
  const { counter, tasks, iters } = workerData;
  const next = new Int32Array(counter);
  let acc = 0, done = 0;
  for (let i; (i = Atomics.add(next, 0, 1)) < tasks; done++) acc ^= work(i + 1, iters);
  parentPort.postMessage({ acc, done });
} else {
  const arg = (name, def) => {
    const i = process.argv.indexOf(name);
    return i > 0 ? Number(process.argv[i + 1]) : def;
  };
  const tasks = arg("--tasks", 1000), iters = arg("--iters", 2_000_000);
  const workers = os.availableParallelism();

  const cpu0 = process.cpuUsage();
  const t0 = performance.now();
  const counter = new SharedArrayBuffer(4);
  const parts = await Promise.all(Array.from({ length: workers }, () => new Promise((resolve, reject) => {
    const w = new Worker(new URL(import.meta.url), { workerData: { counter, tasks, iters } });
    w.once("message", resolve);
    w.once("error", reject);
  })));
  const computeMs = performance.now() - t0;
  const cpu = process.cpuUsage(cpu0);

  let sum = 0, ok = 0;
  for (const p of parts) { sum ^= p.acc; ok += p.done; }
  console.log(JSON.stringify({
    lang: "node", tasks, iters, workers, ok, status: "ok", checksum: sum >>> 0,
    compute_ms: +computeMs.toFixed(3), phase_cpu_ms: +((cpu.user + cpu.system) / 1000).toFixed(1),
  }));
}
