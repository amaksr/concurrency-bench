"""Сценарий 03 на Python: пул на os.process_cpu_count() исполнителей (учитывает affinity).

    --mode threads  (по умолчанию) ThreadPoolExecutor. В обычной сборке CPython потоки делят GIL —
                    байткод исполняет один поток за раз. В free-threaded сборке (python3.14t) GIL нет.
    --mode procs    ProcessPoolExecutor: отдельные интерпретаторы, задачи и результаты ходят через pickle.
    --chunksize K   для procs: задач в одной пересылке. По умолчанию 1, как у Executor.map;
                    0 — задач / (4 × worker'ов), чтобы на мелких задачах IPC не съедал выигрыш.

Зависимостей нет — запускается любым интерпретатором 3.13+.
"""

import argparse
import json
import os
import sys
import time
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor

MASK = 0xFFFFFFFF


def work(seed: int, iters: int) -> int:
    x = seed
    for _ in range(iters):
        x ^= (x << 13) & MASK
        x ^= x >> 17
        x ^= (x << 5) & MASK
    return x


def proc_cpu_ms(pid: int) -> float:
    """user+system процесса из /proc (тики по 10 мс); 0, если /proc нет."""
    try:
        with open(f"/proc/{pid}/stat") as f:
            fields = f.read().rsplit(")", 1)[1].split()
        return (int(fields[11]) + int(fields[12])) * 1000 / os.sysconf("SC_CLK_TCK")
    except (OSError, ValueError, IndexError):
        return 0.0


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--tasks", type=int, default=1000)
    p.add_argument("--iters", type=int, default=20_000)
    p.add_argument("--mode", choices=["threads", "procs"], default="threads")
    p.add_argument("--chunksize", type=int, default=1)
    args = p.parse_args()
    workers = os.process_cpu_count()
    gil = getattr(sys, "_is_gil_enabled", lambda: True)()

    cpu0 = time.process_time()
    t0 = time.perf_counter()
    seeds = range(1, args.tasks + 1)
    iters = [args.iters] * args.tasks
    workers_cpu = 0.0
    if args.mode == "procs":
        with ProcessPoolExecutor(max_workers=workers) as pool:
            chunk = args.chunksize or max(1, args.tasks // (4 * workers))
            results = list(pool.map(work, seeds, iters, chunksize=chunk))
            # CPU worker-процессов — до shutdown, пока они живы (worker'ов порождает forkserver,
            # а не этот процесс, поэтому в RUSAGE_CHILDREN они не попадут).
            workers_cpu = sum(proc_cpu_ms(pid) for pid in pool._processes)
    else:
        with ThreadPoolExecutor(max_workers=workers) as pool:
            results = list(pool.map(work, seeds, iters))
    compute_ms = (time.perf_counter() - t0) * 1000
    cpu_ms = (time.process_time() - cpu0) * 1000 + workers_cpu

    checksum = 0
    for r in results:
        checksum ^= r
    if args.mode == "procs":
        lang = "python-procs" if args.chunksize == 1 else "python-procs-chunk"
    else:
        lang = "python" if gil else "python-ft"
    print(json.dumps({
        "lang": lang, "tasks": args.tasks, "iters": args.iters, "workers": workers, "ok": len(results),
        "status": "ok", "checksum": checksum, "compute_ms": round(compute_ms, 3),
        "phase_cpu_ms": round(cpu_ms, 1), "gil": gil,
    }))


if __name__ == "__main__":
    main()
