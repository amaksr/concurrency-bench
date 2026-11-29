"""Сценарий 04 на Python: общий кэш.

    --part hits    общий dict, ThreadPoolExecutor на os.process_cpu_count() потоков. В обычной сборке потоки
                   делят GIL; в free-threaded (python3.14t) у dict внутренняя блокировка на объект.
    --part flight  asyncio: dict ключ -> задача загрузки, все ждущие одного ключа ждут одну задачу.
    --naive        для flight: «проверил — не нашёл — await load — положил»; между проверкой и записью
                   await, и все конкурентные запросы успевают начать свою загрузку.

Зависимостей нет — запускается любым интерпретатором 3.13+.
"""

import argparse
import asyncio
import json
import os
import sys
import time
from concurrent.futures import ThreadPoolExecutor

M = 0xFFFFFFFF


def mix(x: int) -> int:
    x ^= x >> 16
    x = (x * 0x7FEB352D) & M
    x ^= x >> 15
    x = (x * 0x846CA68B) & M
    x ^= x >> 16
    return x


def val(k: int) -> int:
    return mix(k ^ 0xA5A5A5A5)


def run_range(cache: dict, lo: int, hi: int, keys: int, write_pct: int) -> tuple[int, int, int, int]:
    hot_n = keys // 100
    s = reads = writes = missing = 0
    for i in range(lo, hi):
        h = mix(i + 1)
        g = mix(h ^ 0x9E3779B9)
        key = g % hot_n if ((h >> 8) % 100) < 80 else g % keys
        if h % 100 < write_pct:
            cache[key] = val(key)
            writes += 1
        else:
            v = cache.get(key)
            if v is None:
                missing += 1
            else:
                s += v
                reads += 1
    return s & M, reads, writes, missing


def hits(args) -> dict:
    workers = os.process_cpu_count()
    cache = {k: val(k) for k in range(args.keys)}
    bounds = [(w * args.ops // workers, (w + 1) * args.ops // workers) for w in range(workers)]
    cpu0 = time.process_time()
    t0 = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        parts = list(pool.map(lambda b: run_range(cache, b[0], b[1], args.keys, args.write_pct), bounds))
    compute_ms = (time.perf_counter() - t0) * 1000
    cpu_ms = (time.process_time() - cpu0) * 1000
    gil = getattr(sys, "_is_gil_enabled", lambda: True)()
    missing = sum(p[3] for p in parts)
    return {
        "lang": "python" if gil else "python-ft", "part": "hits", "ops": args.ops, "keys": args.keys,
        "write_pct": args.write_pct, "workers": workers, "reads": sum(p[1] for p in parts),
        "writes": sum(p[2] for p in parts), "missing": missing, "checksum": sum(p[0] for p in parts) & M,
        "status": "ok" if missing == 0 else "failed", "compute_ms": round(compute_ms, 3),
        "phase_cpu_ms": round(cpu_ms, 1), "gil": gil,
    }


async def flight(args) -> dict:
    cache: dict = {}
    loads = 0

    async def load(k: int) -> int:
        nonlocal loads
        loads += 1
        await asyncio.sleep(args.load_ms / 1000)
        return val(k)

    async def get_naive(k: int) -> int:
        if k in cache:
            return cache[k]
        v = await load(k)
        cache[k] = v
        return v

    async def get(k: int) -> int:
        # В кэше лежит задача загрузки: проверка и запись — без await между ними, а event loop
        # однопоточный, поэтому второй запрос того же ключа увидит уже созданную задачу.
        task = cache.get(k)
        if task is None:
            task = asyncio.ensure_future(load(k))
            cache[k] = task
        return await task

    fn = get_naive if args.naive else get
    cpu0 = time.process_time()
    t0 = time.perf_counter()
    async with asyncio.TaskGroup() as tg:
        tasks = [tg.create_task(fn(j % args.keys)) for j in range(args.requests)]
    compute_ms = (time.perf_counter() - t0) * 1000
    cpu_ms = (time.process_time() - cpu0) * 1000

    ok = s = 0
    for j, t in enumerate(tasks):
        v = t.result()
        ok += v == val(j % args.keys)
        s += v
    return {
        "lang": "python-naive" if args.naive else "python", "part": "flight", "requests": args.requests,
        "keys": args.keys, "load_ms": args.load_ms, "workers": 1, "loads": loads, "ok": ok, "checksum": s & M,
        "status": "ok" if ok == args.requests else "failed", "compute_ms": round(compute_ms, 3),
        "phase_cpu_ms": round(cpu_ms, 1),
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--part", choices=["hits", "flight"], default="hits")
    p.add_argument("--ops", type=int, default=2_000_000)
    p.add_argument("--keys", type=int, default=100_000)
    p.add_argument("--write-pct", type=int, default=5)
    p.add_argument("--requests", type=int, default=10_000)
    p.add_argument("--load-ms", type=int, default=100)
    p.add_argument("--naive", action="store_true")
    args = p.parse_args()
    out = hits(args) if args.part == "hits" else asyncio.run(flight(args))
    print(json.dumps(out))
    sys.exit(0 if out["status"] == "ok" else 1)


if __name__ == "__main__":
    main()
