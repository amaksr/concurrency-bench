"""Fan-out на Python: asyncio.TaskGroup + Semaphore + asyncio.timeout + aiohttp.

Запуск:  uv run main.py --url http://127.0.0.1:8080 --n 1000 --concurrency 100
С uvloop: uv run main.py ... --uvloop
"""

import argparse
import asyncio
import json
import sys
import time

import aiohttp


async def fetch(session: aiohttp.ClientSession, sem: asyncio.Semaphore, url: str, item_id: int) -> None:
    async with sem:
        async with session.get(url) as resp:
            if resp.status != 200:
                raise RuntimeError(f"item {item_id}: HTTP {resp.status}")
            body = await resp.json()
            if body.get("id") != item_id:
                raise RuntimeError(f"item {item_id}: got id {body.get('id')}")


async def run(args: argparse.Namespace) -> dict:
    sem = asyncio.Semaphore(args.concurrency)
    ok = 0
    status, error = "ok", None

    # Пул соединений = concurrency, keep-alive по умолчанию.
    connector = aiohttp.TCPConnector(limit=args.concurrency)
    async with aiohttp.ClientSession(connector=connector) as session:

        async def task(i: int) -> None:
            nonlocal ok
            path = "fail" if i == args.fail_at else "item"
            await fetch(session, sem, f"{args.url}/{path}/{i}", i)
            ok += 1  # один поток, гонки нет

        start = time.perf_counter()
        try:
            # TaskGroup: первая ошибка отменяет все остальные задачи группы.
            async with asyncio.timeout(args.timeout_ms / 1000):
                async with asyncio.TaskGroup() as tg:
                    for i in range(args.n):
                        tg.create_task(task(i))
        except TimeoutError:
            status, error = "timeout", "deadline exceeded"
        except ExceptionGroup as eg:  # так TaskGroup сообщает об ошибках задач
            status, error = "failed", str(eg.exceptions[0])
        elapsed_ms = (time.perf_counter() - start) * 1000

    res = {
        "lang": "python-uvloop" if args.uvloop else "python",
        "n": args.n,
        "concurrency": args.concurrency,
        "ok": ok,
        "status": status,
        "elapsed_ms": round(elapsed_ms, 3),
    }
    if error:
        res["error"] = error
    return res


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--url", default="http://127.0.0.1:8080")
    p.add_argument("--n", type=int, default=1000)
    p.add_argument("--concurrency", type=int, default=100)
    p.add_argument("--timeout-ms", type=int, default=30000)
    p.add_argument("--fail-at", type=int, default=-1)
    p.add_argument("--uvloop", action="store_true", help="uvloop (только Linux/macOS)")
    args = p.parse_args()

    if args.uvloop:
        import uvloop
        res = uvloop.run(run(args))
    else:
        res = asyncio.run(run(args))
    print(json.dumps(res))
    sys.exit(0 if res["status"] == "ok" else 1)


if __name__ == "__main__":
    main()
