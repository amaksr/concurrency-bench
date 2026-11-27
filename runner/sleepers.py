# /// script
# requires-python = ">=3.11"
# dependencies = ["psutil>=5.9"]
# ///
"""Раннер сценария 02-sleepers: N задач, ждущих общий шлагбаум.

    uv run runner/sleepers.py --profile quick                 # ~2 мин
    uv run runner/sleepers.py --profile full                  # как в README
    uv run runner/sleepers.py --langs go,java --matrix 1000000 --reps 3
    uv run runner/sleepers.py --report a.csv b.csv            # склеить прогоны в markdown-таблицы

Сервер не нужен: раннер запускает клиента, меряет wall time, CPU и пиковый RSS процесса,
а клиент сам сообщает время создания задач, время пробуждения и RSS до и после.
Результаты: results/<дата>-<хост>/sleepers-HHMMSS.{csv,json,md}.
"""

import argparse
import csv
import datetime as dt
import json
import os
import platform
import socket
import statistics
import sys
from pathlib import Path

import psutil

from fanout import EXE, PY_VENV, ROOT, auto_layout, cpu_model, parse_cpus, run_client, runtime_versions

SCN = ROOT / "scenarios/02-sleepers"
CLIENTS = {
    "go": [str(ROOT / f"bin/sleepers-go{EXE}")],
    "rust": [str(ROOT / f"bin/sleepers-rust{EXE}")],
    "java": ["java", "-cp", str(ROOT / "bin/java-sleepers"), "Main"],
    "java-platform": ["java", "-cp", str(ROOT / "bin/java-sleepers"), "Main", "--threads", "platform"],
    "kotlin": ["java", "-cp",
               f"{ROOT / 'bin/kotlin-sleepers/classes'}{os.pathsep}{ROOT / 'bin/kotlin-sleepers/lib'}{os.sep}*",
               "MainKt"],
    "csharp": [str(ROOT / f"bin/csharp-sleepers/sleepers-csharp{EXE}")],
    "node": ["node", str(SCN / "node/main.mjs")],
    "elixir": [str(ROOT / f"bin/elixir-sleepers/bin/sleepers{'.bat' if sys.platform == 'win32' else ''}"),
               "eval", "Sleepers.main"],
    "python": [str(PY_VENV), str(SCN / "python/main.py")],
}
# Идиоматичный Task.async + Task.await_many: снятие монитора с :flush на каждой задаче
# просматривает почтовый ящик главного процесса — O(N) на задачу.
CLIENTS["elixir-task"] = CLIENTS["elixir"] + ["--mode", "task"]
# Контроль к медленному пробуждению virtual threads (в профили не входят, только через --langs):
# один и тот же шлагбаум CompletableFuture у Java VT и у корутин Kotlin
CLIENTS["java-future"] = CLIENTS["java"] + ["--gate", "future"]
CLIENTS["kotlin-future"] = CLIENTS["kotlin"] + ["--gate", "future"]
# и число carrier-потоков планировщика VT (по умолчанию = числу доступных ядер, у клиента их 6).
for _p in (1, 2, 6, 12):
    CLIENTS[f"java-p{_p}"] = ["java", f"-Djdk.virtualThreadScheduler.parallelism={_p}"] + CLIENTS["java"][1:]
if sys.platform != "win32":
    CLIENTS["python-uvloop"] = CLIENTS["python"] + ["--uvloop"]
# Потоки ОС — базовая линия, миллион их не создать (лимиты ядра и память под стеки).
MAX_N = {"java-platform": 100_000}
# Зависший клиент (например, кончились потоки ОС) не должен вешать весь прогон.
CLIENT_TIMEOUT_S = 300

PROFILES = {
    "quick": {"matrix": "10000,100000", "reps": 3,
              "langs": ["go", "rust", "java", "kotlin", "csharp", "node", "elixir", "python"]},
    "full": {"matrix": "10000,100000,1000000", "reps": 5,
             "langs": ["go", "rust", "java", "java-platform", "kotlin", "csharp", "node", "elixir",
                       "elixir-task", "python", "python-uvloop"]},
}

FLOAT_FIELDS = {"spawn_ms", "release_ms", "phase_cpu_ms", "cpu_ms", "wall_ms", "peak_rss_mb", "bytes_per_task"}
INT_FIELDS = {"n", "rep", "rss_base_kb", "rss_parked_kb"}


def load_rows(path: Path) -> list[dict]:
    rows = []
    with path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            for k in list(r):
                if r[k] == "":
                    r[k] = None
                elif k in INT_FIELDS:
                    r[k] = int(r[k])
                elif k in FLOAT_FIELDS:
                    r[k] = float(r[k])
            r["valid"] = r["valid"] in ("True", True)
            rows.append(r)
    return rows


def summarize(rows: list[dict]) -> list[dict]:
    keys = list(dict.fromkeys((r["n"], r["lang"]) for r in rows))
    out = []
    for n, lang in keys:
        rs = [r for r in rows if (r["n"], r["lang"]) == (n, lang) and r["valid"]]
        if not rs:
            out.append({"n": n, "lang": lang, "valid": 0})
            continue
        med = lambda key: statistics.median(r[key] for r in rs)
        spawns = [r["spawn_ms"] for r in rs]
        out.append({
            "n": n, "lang": lang, "valid": len(rs),
            "bytes": med("bytes_per_task"),
            "spawn_ms": med("spawn_ms"), "spawn_us": med("spawn_ms") * 1000 / n,
            "spread": (max(spawns) - min(spawns)) / statistics.median(spawns),
            "release_ms": med("release_ms"),
            "cpu_us": med("phase_cpu_ms") * 1000 / n,
            "rss": med("peak_rss_mb"),
        })
    return out


def console(summary: list[dict]) -> str:
    lines = [f"{'n':>8} {'lang':14} {'B/task':>8} {'spawn,ms':>9} {'us/task':>8} {'spread':>6} "
             f"{'release,ms':>10} {'cpu_us/task':>11} {'peak RSS,MB':>11}"]
    for s in summary:
        if not s["valid"]:
            lines.append(f"{s['n']:>8} {s['lang']:14} нет валидных прогонов")
            continue
        lines.append(f"{s['n']:>8} {s['lang']:14} {s['bytes']:>8.0f} {s['spawn_ms']:>9.1f} {s['spawn_us']:>8.2f} "
                     f"{s['spread']:>6.1%} {s['release_ms']:>10.1f} {s['cpu_us']:>11.2f} {s['rss']:>11.1f}")
    return "\n".join(lines)


def num(x: float, fmt: str) -> str:
    return format(x, fmt).replace(",", " ")


def markdown_tables(summary: list[dict]) -> str:
    parts = []
    for n in dict.fromkeys(s["n"] for s in summary):
        group = [s for s in summary if s["n"] == n]
        parts.append(f"#### N = {num(n, ',')}\n")
        parts.append("| Вариант | Байт на задачу | Создание, мс | мкс на задачу | Разброс | Пробуждение, мс "
                     "| CPU, мкс на задачу | Пиковый RSS, МБ |")
        parts.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for s in sorted(group, key=lambda s: (not s["valid"], s.get("bytes", 0))):
            if not s["valid"]:
                parts.append(f"| {s['lang']} | — | — | — | — | — | — | — |")
                continue
            parts.append(f"| {s['lang']} | {num(s['bytes'], ',.0f')} | {num(s['spawn_ms'], ',.0f')} "
                         f"| {s['spawn_us']:.2f} | {s['spread']:.1%} | {num(s['release_ms'], ',.0f')} "
                         f"| {s['cpu_us']:.2f} | {num(s['rss'], ',.0f')} |")
        parts.append("")
    return "\n".join(parts)


LEGEND = """\
- **Байт на задачу** — (RSS с припаркованными задачами − RSS до их создания) / N, медиана.
- **Создание** — от начала цикла создания до момента, когда все N задач дошли до ожидания.
- **Разброс** — (max − min) / медиана времени создания по прогонам.
- **Пробуждение** — от открытия шлагбаума до завершения всех задач.
- **CPU** — user+system время процесса за обе фазы, на одну задачу.
- **Пиковый RSS** — процесса целиком, вместе с рантаймом.
"""


def validate(res: dict, n: int) -> list[str]:
    problems = []
    if res.get("status") != "ok":
        problems.append(f"status={res.get('status')}")
    if res.get("ok") != n:
        problems.append(f"ok={res.get('ok')} != n={n}")
    if not res.get("rss_parked_kb"):
        problems.append("нет rss_parked_kb")
    return problems


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--profile", choices=list(PROFILES), default="quick")
    p.add_argument("--langs", help=f"через запятую; доступно: {','.join(CLIENTS)}")
    p.add_argument("--reps", type=int)
    p.add_argument("--matrix", help="значения N через запятую, например 10000,1000000")
    p.add_argument("--cpus", choices=["auto", "none"], default="none")
    p.add_argument("--client-cpus", help="ядра для клиента, напр. 6-11 (Linux)")
    p.add_argument("--runner-cpus", help="ядра для самого раннера (Linux)")
    p.add_argument("--server-cpus", help="не используется (сервера нет); принимается для совместимости")
    p.add_argument("--report", nargs="+", type=Path, metavar="CSV",
                   help="не мерить, а склеить CSV в markdown-таблицы (при совпадении ячейки побеждает последний)")
    args = p.parse_args()

    if args.report:
        cells = {}
        for path in args.report:
            for s in summarize(load_rows(path)):
                cells[(s["n"], s["lang"])] = s
        print(markdown_tables(list(cells.values())))
        return

    prof = PROFILES[args.profile]
    matrix = [int(x) for x in (args.matrix or prof["matrix"]).split(",")]
    reps = args.reps or prof["reps"]
    langs = [l for l in (args.langs or ",".join(prof["langs"])).split(",") if l]
    unknown = [l for l in langs if l not in CLIENTS]
    if unknown:
        sys.exit(f"неизвестные варианты: {unknown}; доступно: {','.join(CLIENTS)}")

    layout = "задана вручную" if args.client_cpus else "без привязки к ядрам"
    if args.cpus == "auto" and not args.client_cpus:
        _, args.client_cpus, args.runner_cpus, layout = auto_layout()
    client_cpus = parse_cpus(args.client_cpus)
    if (runner_cpus := parse_cpus(args.runner_cpus)):
        os.sched_setaffinity(0, runner_cpus)
    print(f"Профиль {args.profile}: N={matrix} reps={reps}\nЯдра клиента: {args.client_cpus or '—'} ({layout})",
          flush=True)

    out_dir = ROOT / "results" / f"{dt.date.today()}-{socket.gethostname()}"
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"sleepers-{dt.datetime.now():%H%M%S}.csv"
    machine = {
        "date": dt.datetime.now().isoformat(timespec="seconds"),
        "platform": platform.platform(), "cpu": cpu_model(),
        "cores_logical": psutil.cpu_count(), "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
        "versions": runtime_versions(), "profile": args.profile, "client_cpus": args.client_cpus,
        "runner_cpus": args.runner_cpus, "cpu_layout": layout, "reps": reps,
        "matrix": matrix, "langs": langs,
    }
    csv_path.with_suffix(".json").write_text(json.dumps(machine, indent=2), encoding="utf-8")

    rows = []
    for n in matrix:
        for lang in langs:
            if n > MAX_N.get(lang, n):
                continue
            for rep in range(reps):
                cmd = CLIENTS[lang] + ["--n", str(n)]
                try:
                    res, wall, rss, cpu = run_client(cmd, client_cpus, timeout_s=CLIENT_TIMEOUT_S)
                    problems = validate(res, n)
                except RuntimeError as e:  # клиент упал без JSON (например, не хватило лимитов ОС)
                    res, wall, rss, cpu, problems = {}, 0.0, 0.0, 0.0, [str(e).splitlines()[0][:200]]
                if problems:
                    print(f"!! {lang} n={n}: {'; '.join(problems)}", flush=True)
                base, parked = res.get("rss_base_kb") or 0, res.get("rss_parked_kb") or 0
                rows.append({
                    "lang": lang, "n": n, "rep": rep,
                    "spawn_ms": res.get("spawn_ms", ""), "release_ms": res.get("release_ms", ""),
                    "rss_base_kb": base, "rss_parked_kb": parked,
                    "bytes_per_task": round((parked - base) * 1024 / n, 1),
                    "phase_cpu_ms": res.get("phase_cpu_ms", ""), "cpu_ms": round(cpu, 1),
                    "wall_ms": round(wall, 1), "peak_rss_mb": round(rss, 1), "valid": not problems,
                })
            print(f"  done {lang} n={n}", flush=True)

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    summary = summarize(load_rows(csv_path))
    md_path = csv_path.with_suffix(".md")
    md_path.write_text(f"# Сценарий 02: N ждущих задач\n\n{markdown_tables(summary)}\n{LEGEND}", encoding="utf-8")
    print(f"\nМедианы по {reps} прогонам\n{console(summary)}")
    print(f"\nCSV:   {csv_path.relative_to(ROOT)}\nОтчёт: {md_path.relative_to(ROOT)}")
    if not all(r["valid"] for r in rows):
        sys.exit(1)


if __name__ == "__main__":
    main()
