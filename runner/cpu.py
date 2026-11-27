# /// script
# requires-python = ">=3.11"
# dependencies = ["psutil>=5.9"]
# ///
"""Раннер сценария 03-cpu: CPU-bound работа на 1…N ядрах.

    uv run runner/cpu.py --profile quick --cpus auto           # ~3 мин
    uv run runner/cpu.py --profile full --cpus auto            # как в README
    uv run runner/cpu.py --langs go,python,python-ft --matrix 1,6 --grains coarse --reps 3 --client-cpus 6-11
    uv run runner/cpu.py --report a.csv b.csv                  # склеить прогоны в markdown-таблицы

Значения матрицы — число ядер W: клиент привязывается к первым W ядрам клиента
(--client-cpus или --cpus auto; без них — к ядрам, доступным раннеру). Потоки клиент
не задаёт — рантайм выбирает их сам по числу доступных ядер.

Гранулярность: coarse — 1 000 задач, fine — 100 000 задач в 100 раз короче. Работа одна и та же,
поэтому разница во времени — цена задач и планировщика.
Результаты: results/<дата>-<хост>/cpu-HHMMSS.{csv,json,md}.
"""

import argparse
import csv
import datetime as dt
import json
import os
import platform
import socket
import statistics
import subprocess
import sys
from pathlib import Path

import psutil

from fanout import EXE, PY_VENV, ROOT, auto_layout, cpu_list, cpu_model, run_client, runtime_versions

SCN = ROOT / "scenarios/03-cpu"
PY_FT = SCN / "python/.venv-ft" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
CLIENTS = {
    "cpp": [str(ROOT / f"bin/cpu-cpp{EXE}")],
    "go": [str(ROOT / f"bin/cpu-go{EXE}")],
    "rust": [str(ROOT / f"bin/cpu-rust{EXE}")],
    "java": ["java", "-cp", str(ROOT / "bin/java-cpu"), "Main"],
    "kotlin": ["java", "-cp",
               f"{ROOT / 'bin/kotlin-cpu/classes'}{os.pathsep}{ROOT / 'bin/kotlin-cpu/lib'}{os.sep}*",
               "MainKt"],
    "csharp": [str(ROOT / f"bin/csharp-cpu/cpu-csharp{EXE}")],
    "node": ["node", str(SCN / "node/main.mjs")],
    "elixir": [str(ROOT / f"bin/elixir-cpu/bin/cpu{'.bat' if sys.platform == 'win32' else ''}"),
               "eval", "Cpu.main"],
    "python": [str(PY_VENV), str(SCN / "python/main.py")],
    "python-ft": [str(PY_FT), str(SCN / "python/main.py")],
}
CLIENTS["java-vt"] = CLIENTS["java"] + ["--mode", "vt"]
CLIENTS["elixir-workers"] = CLIENTS["elixir"] + ["--mode", "workers"]
CLIENTS["python-procs"] = CLIENTS["python"] + ["--mode", "procs"]
# chunksize 0 = задач / (4 × worker'ов): пересылок в сотни раз меньше.
CLIENTS["python-procs-chunk"] = CLIENTS["python-procs"] + ["--chunksize", "0"]

# Гранулярность -> (задач, делитель итераций).
GRAINS = {"coarse": (1_000, 1), "fine": (100_000, 100)}
# Итераций на задачу при coarse: медленным рантаймам — меньше, чтобы прогон на одном ядре шёл
# секунды, а не минуты. Сравниваются нс на итерацию и ускорение относительно своего же одного ядра.
ITERS = {"elixir": 500_000, "elixir-workers": 500_000,
         "python": 20_000, "python-ft": 20_000, "python-procs": 20_000, "python-procs-chunk": 20_000}
DEFAULT_ITERS = 2_000_000
# Эталонные контрольные суммы (XOR результатов задач): (задач, итераций) -> сумма.
EXPECTED = {
    (1_000, 2_000_000): 1089664614, (100_000, 20_000): 3252904888,
    (1_000, 500_000): 1335566981, (100_000, 5_000): 4250781832,
    (1_000, 20_000): 3444617195, (100_000, 200): 3337673328,
    (1_000, 200_000): 347736541,
}
CLIENT_TIMEOUT_S = 600

PROFILES = {
    "quick": {"matrix": "1,6", "reps": 3, "grains": "coarse,fine",
              "langs": ["cpp", "go", "rust", "java", "csharp", "node", "elixir", "python", "python-ft",
                        "python-procs"]},
    "full": {"matrix": "1,2,4,6", "reps": 5, "grains": "coarse,fine",
             "langs": ["cpp", "go", "rust", "java", "java-vt", "kotlin", "csharp", "node", "elixir",
                       "elixir-workers", "python", "python-ft", "python-procs", "python-procs-chunk"]},
}

FLOAT_FIELDS = {"compute_ms", "phase_cpu_ms", "cpu_ms", "wall_ms", "peak_rss_mb"}
INT_FIELDS = {"cores", "rep", "tasks", "iters", "workers"}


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
    keys = list(dict.fromkeys((r["grain"], r["cores"], r["lang"]) for r in rows))
    out = []
    for grain, cores, lang in keys:
        rs = [r for r in rows if (r["grain"], r["cores"], r["lang"]) == (grain, cores, lang) and r["valid"]]
        if not rs:
            out.append({"grain": grain, "cores": cores, "lang": lang, "valid": 0})
            continue
        med = lambda key: statistics.median(r[key] for r in rs)
        times = [r["compute_ms"] for r in rs]
        out.append({
            "grain": grain, "cores": cores, "lang": lang, "valid": len(rs),
            "tasks": rs[0]["tasks"], "iters": rs[0]["iters"],
            "workers": statistics.median(r["workers"] for r in rs),
            "ms": med("compute_ms"),
            "ns_iter": med("compute_ms") * 1e6 / (rs[0]["tasks"] * rs[0]["iters"]),
            "spread": (max(times) - min(times)) / statistics.median(times),
            "busy": med("phase_cpu_ms") / med("compute_ms"),
            "rss": med("peak_rss_mb"),
        })
    # Ускорение — относительно крупных задач на одном ядре того же варианта: так в нём видна
    # и параллельность, и цена мелких задач. Объём работы у coarse и fine одинаковый.
    base = {s["lang"]: s["ms"] for s in out if s["valid"] and s["cores"] == 1 and s["grain"] == "coarse"}
    for s in out:
        if s["valid"] and s["lang"] in base:
            s["speedup"] = base[s["lang"]] / s["ms"]
    return out


def console(summary: list[dict]) -> str:
    lines = [f"{'grain':6} {'cores':>5} {'lang':13} {'workers':>7} {'tasks':>7} {'iters':>8} {'ms':>9} "
             f"{'ns/iter':>8} {'spread':>6} {'speedup':>7} {'busy':>5} {'RSS,MB':>7}"]
    for s in summary:
        if not s["valid"]:
            lines.append(f"{s['grain']:6} {s['cores']:>5} {s['lang']:13} нет валидных прогонов")
            continue
        sp = f"{s['speedup']:.2f}" if "speedup" in s else "—"
        lines.append(f"{s['grain']:6} {s['cores']:>5} {s['lang']:13} {s['workers']:>7.0f} {s['tasks']:>7} "
                     f"{s['iters']:>8} {s['ms']:>9.1f} {s['ns_iter']:>8.2f} {s['spread']:>6.1%} {sp:>7} "
                     f"{s['busy']:>5.2f} {s['rss']:>7.1f}")
    return "\n".join(lines)


def num(x: float, fmt: str) -> str:
    return format(x, fmt).replace(",", " ")


GRAIN_TITLE = {"coarse": "Крупные задачи: 1 000", "fine": "Мелкие задачи: 100 000, каждая в 100 раз короче"}


def markdown_tables(summary: list[dict]) -> str:
    cell = {(s["grain"], s["cores"], s["lang"]): s for s in summary if s["valid"]}
    grains = [g for g in GRAINS if any(s["grain"] == g for s in summary)]
    cores = sorted(dict.fromkeys(s["cores"] for s in summary))
    langs = list(dict.fromkeys(s["lang"] for s in summary))
    top = max(cores)
    one = lambda l: cell.get(("coarse", 1, l))
    order = sorted(langs, key=lambda l: (one(l) is None, one(l)["ns_iter"] if one(l) else 0))
    sp = lambda s: f"{s['speedup']:.2f}×" if s and "speedup" in s else "—"

    # Сводная: скорость одного ядра, ускорение на крупных задачах, цена мелких.
    multi = [c for c in cores if c > 1]
    head = ["Вариант", "нс на итерацию, 1 ядро"] + [f"Ускорение на {c}" for c in multi]
    if "fine" in grains:
        head.append(f"Мелкие задачи: ускорение на {top}")
    head.append(f"Ядер занято на {top}")
    parts = ["| " + " | ".join(head) + " |", "|---|" + "---:|" * (len(head) - 1)]
    for lang in order:
        b = one(lang)
        row = [lang, f"{b['ns_iter']:.2f}" if b else "—"]
        row += [sp(cell.get(("coarse", c, lang))) for c in multi]
        if "fine" in grains:
            row.append(sp(cell.get(("fine", top, lang))))
        t = cell.get(("coarse", top, lang))
        row.append(f"{t['busy']:.1f}" if t else "—")
        parts.append("| " + " | ".join(row) + " |")
    parts.append("")

    # Подробно: по таблице на гранулярность, время по числу ядер.
    for g in grains:
        parts.append(f"#### {GRAIN_TITLE[g]}\n")
        parts.append("| Вариант | Итераций на задачу | " + " | ".join(f"{c} яд., мс" for c in cores)
                     + f" | Ускорение на {top} | Ядер занято на {top} | Макс. разброс | Пиковый RSS, МБ |")
        parts.append("|---|---:|" + "---:|" * (len(cores) + 4))
        for lang in order:
            ss = [cell.get((g, c, lang)) for c in cores]
            if not any(ss):
                continue
            present = [s for s in ss if s]
            t = cell.get((g, top, lang))
            row = [lang, num(present[0]["iters"], ",")]
            row += [num(s["ms"], ",.0f") if s else "—" for s in ss]
            row += [sp(t), f"{t['busy']:.1f}" if t else "—",
                    f"{max(s['spread'] for s in present):.1%}", num(max(s["rss"] for s in present), ",.0f")]
            parts.append("| " + " | ".join(row) + " |")
        parts.append("")
    return "\n".join(parts)


LEGEND = """\
- **нс на итерацию** — время / (задач × итераций на задачу) на одном ядре, крупные задачи.
- **Ускорение** — время крупных задач на 1 ядре / время на W ядрах того же варианта; идеал — W.
  У мелких задач — относительно того же базового времени: потери на них — цена задач и планировщика.
- **Ядер занято** — CPU-время процесса (вместе с worker-процессами) / время.
- **Разброс** — (max − min) / медиана времени по прогонам, худший по числу ядер.
- Рантайм сам выбирает число потоков по доступным ядрам; во всех прогонах оно совпало с W.
"""


def validate(res: dict, lang: str, tasks: int, iters: int) -> list[str]:
    problems = []
    if res.get("status") != "ok":
        problems.append(f"status={res.get('status')}")
    if res.get("ok") != tasks:
        problems.append(f"ok={res.get('ok')} != tasks={tasks}")
    if (tasks, iters) in EXPECTED and res.get("checksum") != EXPECTED[(tasks, iters)]:
        problems.append(f"checksum={res.get('checksum')} != {EXPECTED[(tasks, iters)]}")
    if lang == "python-ft" and res.get("gil") is not False:
        problems.append("free-threaded сборка, но GIL включён")
    return problems


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--profile", choices=list(PROFILES), default="quick")
    p.add_argument("--langs", help=f"через запятую; доступно: {','.join(CLIENTS)}")
    p.add_argument("--reps", type=int)
    p.add_argument("--matrix", help="числа ядер через запятую, например 1,2,4,6")
    p.add_argument("--grains", help=f"гранулярность через запятую: {','.join(GRAINS)}")
    p.add_argument("--cpus", choices=["auto", "none"], default="none")
    p.add_argument("--client-cpus", help="ядра для клиента, напр. 6-11 (Linux)")
    p.add_argument("--runner-cpus", help="ядра для самого раннера (Linux)")
    p.add_argument("--server-cpus", help="не используется (сервера нет); принимается для совместимости")
    p.add_argument("--report", nargs="+", type=Path, metavar="CSV",
                   help="не мерить, а склеить CSV в markdown-таблицы (вариант берётся из последнего файла с ним)")
    args = p.parse_args()

    if args.report:
        per_file = [(path, load_rows(path)) for path in args.report]
        last = {r["lang"]: path for path, rows in per_file for r in rows}
        # Вариант — целиком из одного прогона: ускорение считается относительно его же одного ядра.
        print(markdown_tables(summarize([r for path, rows in per_file for r in rows if last[r["lang"]] == path])))
        return

    prof = PROFILES[args.profile]
    matrix = [int(x) for x in (args.matrix or prof["matrix"]).split(",")]
    grains = [g for g in (args.grains or prof["grains"]).split(",") if g]
    reps = args.reps or prof["reps"]
    langs = [l for l in (args.langs or ",".join(prof["langs"])).split(",") if l]
    unknown = [l for l in langs if l not in CLIENTS] + [g for g in grains if g not in GRAINS]
    if unknown:
        sys.exit(f"неизвестные варианты: {unknown}; доступно: {','.join(CLIENTS)}; гранулярность: {','.join(GRAINS)}")

    layout = "задана вручную" if args.client_cpus else "ядра раннера"
    if args.cpus == "auto" and not args.client_cpus:
        _, args.client_cpus, args.runner_cpus, layout = auto_layout()
    if not hasattr(os, "sched_setaffinity"):
        pool = None
        matrix = [os.cpu_count()]
        print("(привязка к ядрам не поддерживается на этой ОС — только все ядра)")
    else:
        pool = cpu_list(args.client_cpus) if args.client_cpus else sorted(os.sched_getaffinity(0))
        if args.runner_cpus:
            os.sched_setaffinity(0, set(cpu_list(args.runner_cpus)))
        skipped = [w for w in matrix if w > len(pool)]
        matrix = [w for w in matrix if w <= len(pool)]
        if skipped:
            print(f"(ядер для клиента {len(pool)}: пропускаю {skipped})")
    print(f"Профиль {args.profile}: ядер={matrix} гранулярность={grains} reps={reps}\n"
          f"Ядра клиента: {pool or '—'} ({layout})", flush=True)

    out_dir = ROOT / "results" / f"{dt.date.today()}-{socket.gethostname()}"
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"cpu-{dt.datetime.now():%H%M%S}.csv"
    versions = runtime_versions()
    if PY_FT.exists():
        versions["python-ft"] = subprocess.run([str(PY_FT), "--version"],
                                               capture_output=True, text=True).stdout.strip()
    if (v := ROOT / "bin/CPP_VERSION").exists():
        versions["cpp"] = v.read_text().strip()
    machine = {
        "date": dt.datetime.now().isoformat(timespec="seconds"),
        "platform": platform.platform(), "cpu": cpu_model(),
        "cores_logical": psutil.cpu_count(), "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
        "versions": versions, "profile": args.profile, "client_cpus": args.client_cpus,
        "runner_cpus": args.runner_cpus, "cpu_layout": layout, "reps": reps,
        "matrix": matrix, "grains": grains, "langs": langs,
    }
    csv_path.with_suffix(".json").write_text(json.dumps(machine, indent=2), encoding="utf-8")

    rows = []
    for grain in grains:
        tasks, div = GRAINS[grain]
        for cores in matrix:
            cpus = set(pool[:cores]) if pool else None
            for lang in langs:
                iters = ITERS.get(lang, DEFAULT_ITERS) // div
                for rep in range(reps):
                    cmd = CLIENTS[lang] + ["--tasks", str(tasks), "--iters", str(iters)]
                    try:
                        res, wall, rss, cpu = run_client(cmd, cpus, timeout_s=CLIENT_TIMEOUT_S)
                        problems = validate(res, lang, tasks, iters)
                    except (RuntimeError, OSError) as e:
                        res, wall, rss, cpu, problems = {}, 0.0, 0.0, 0.0, [str(e).splitlines()[0][:200]]
                    if problems:
                        print(f"!! {lang} {grain} cores={cores}: {'; '.join(problems)}", flush=True)
                    elif pool and res.get("workers") != cores:
                        print(f"?? {lang} cores={cores}: рантайм насчитал {res.get('workers')} ядер", flush=True)
                    rows.append({
                        "lang": lang, "grain": grain, "cores": cores, "rep": rep, "tasks": tasks, "iters": iters,
                        "workers": res.get("workers", ""), "checksum": res.get("checksum", ""),
                        "compute_ms": res.get("compute_ms", ""), "phase_cpu_ms": res.get("phase_cpu_ms", ""),
                        "cpu_ms": round(cpu, 1), "wall_ms": round(wall, 1), "peak_rss_mb": round(rss, 1),
                        "valid": not problems,
                    })
                print(f"  done {lang} {grain} cores={cores}", flush=True)

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    summary = summarize(load_rows(csv_path))
    md_path = csv_path.with_suffix(".md")
    md_path.write_text(f"# Сценарий 03: CPU-bound на 1…N ядрах\n\n{markdown_tables(summary)}\n{LEGEND}",
                       encoding="utf-8")
    print(f"\nМедианы по {reps} прогонам\n{console(summary)}")
    print(f"\nCSV:   {csv_path.relative_to(ROOT)}\nОтчёт: {md_path.relative_to(ROOT)}")
    if not all(r["valid"] for r in rows):
        sys.exit(1)


if __name__ == "__main__":
    main()
