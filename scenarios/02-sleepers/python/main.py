"""Сценарий 02 на Python: N задач asyncio ждут общий asyncio.Event.

Задача asyncio — объект Task вокруг корутины; приостановленная корутина хранит свой фрейм в куче.
Задачи создаются через TaskGroup.create_task, TaskGroup же ждёт завершения всех.
Только стандартная библиотека; --uvloop — тот же код на uvloop (Linux/macOS).
"""

import argparse
import asyncio
import json
import time


def rss_kb() -> int:
    try:
        with open("/proc/self/status") as f:
            for line in f:
                if line.startswith("VmRSS:"):
                    return int(line.split()[1])
    except OSError:
        pass
    return 0


async def main(n: int, lang: str) -> int:
    parked = 0
    done = 0
    all_parked = asyncio.Event()
    gate = asyncio.Event()

    async def worker() -> None:
        nonlocal parked, done
        parked += 1
        if parked == n:
            all_parked.set()
        await gate.wait()
        done += 1

    rss_base = rss_kb()
    cpu0 = time.process_time()
    t0 = time.perf_counter()

    async with asyncio.TaskGroup() as tg:
        for _ in range(n):
            tg.create_task(worker())
        await all_parked.wait()
        spawn_ms = (time.perf_counter() - t0) * 1000
        rss_parked = rss_kb()
        t1 = time.perf_counter()
        gate.set()
    release_ms = (time.perf_counter() - t1) * 1000
    cpu_ms = (time.process_time() - cpu0) * 1000

    status = "ok" if done == n else "failed"
    print(json.dumps({
        "lang": lang, "n": n, "ok": done, "status": status,
        "spawn_ms": round(spawn_ms, 3), "release_ms": round(release_ms, 3),
        "rss_base_kb": rss_base, "rss_parked_kb": rss_parked, "phase_cpu_ms": round(cpu_ms, 1),
    }))
    return 0 if status == "ok" else 1


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--n", type=int, default=100_000)
    p.add_argument("--uvloop", action="store_true")
    a = p.parse_args()
    if a.uvloop:
        import uvloop
        raise SystemExit(uvloop.run(main(a.n, "python-uvloop")))
    raise SystemExit(asyncio.run(main(a.n, "python")))
