# /// script
# requires-python = ">=3.11"
# dependencies = ["psutil>=5.9"]
# ///
"""Раннер сценария 04-cache: общий кэш.

    uv run runner/cache.py --profile quick --cpus auto           # ~4 мин
    uv run runner/cache.py --profile full --cpus auto            # как в README
    uv run runner/cache.py --parts flight --langs java,java-future --reps 3 --client-cpus 6-11
    uv run runner/cache.py --report a.csv b.csv                  # склеить прогоны в markdown-таблицы

hits — W исполнителей над общим словарём, W = 1…6 ядер (как в сценарии 03: клиент привязывается к первым W
ядрам, потоки рантайм выбирает сам); две смеси: 5% и 50% записей.
flight — 10 000 одновременных запросов к 100 ключам, промах = загрузка 100 мс; на всех ядрах клиента.
Результаты: results/<дата>-<хост>/cache-HHMMSS.{csv,json,md}.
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

SCN = ROOT / "scenarios/04-cache"
PY_FT = ROOT / "scenarios/03-cpu/python/.venv-ft" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")
_go = [str(ROOT / f"bin/cache-go{EXE}")]
_rust = [str(ROOT / f"bin/cache-rust{EXE}")]
_java = ["java", "-cp", str(ROOT / "bin/java-cache"), "Main"]
_kotlin = ["java", "-cp", f"{ROOT / 'bin/kotlin-cache/classes'}{os.pathsep}{ROOT / 'bin/kotlin-cache/lib'}{os.sep}*",
           "MainKt"]
_csharp = [str(ROOT / f"bin/csharp-cache/cache-csharp{EXE}")]
_node = ["node", str(SCN / "node/main.mjs")]
_py = [str(PY_VENV), str(SCN / "python/main.py")]
_elixir = [str(ROOT / f"bin/elixir-cache/bin/cache{'.bat' if sys.platform == 'win32' else ''}"), "eval", "Cache.main"]

HITS = {
    "go": _go, "go-syncmap": _go + ["--impl", "syncmap"],
    "rust": _rust, "rust-dashmap": _rust + ["--impl", "dashmap"],
    "java": _java, "csharp": _csharp, "node": _node,
    "python": _py, "python-ft": [str(PY_FT), str(SCN / "python/main.py")],
    "elixir-ets": _elixir + ["--mode", "ets"], "elixir-genserver": _elixir + ["--mode", "genserver"],
}
FLIGHT = {
    "go": _go, "rust": _rust, "java": _java, "java-future": _java + ["--mode", "future"], "kotlin": _kotlin,
    "csharp": _csharp, "csharp-lazy": _csharp + ["--mode", "lazy"], "node": _node,
    "python": _py, "python-naive": _py + ["--naive"], "elixir": _elixir,
}
PART_CLIENTS = {"hits": HITS, "flight": FLIGHT}

KEYS = 100_000
MIXES = {"read": 5, "write": 50}  # смесь -> процент записей
# Операций на прогон: медленным рантаймам — меньше, чтобы прогон на одном ядре шёл секунды.
# Сравниваются операции в секунду и ускорение относительно своего же одного ядра.
OPS = {"python": 2_000_000, "python-ft": 2_000_000, "elixir-ets": 2_000_000, "elixir-genserver": 500_000}
DEFAULT_OPS = 20_000_000
# Эталонные контрольные суммы hits: (операций, % записей) -> сумма прочитанных значений mod 2^32, KEYS = 100 000.
EXPECTED = {
    (20_000_000, 5): 1607715905, (20_000_000, 50): 4131235921,
    (2_000_000, 5): 3906932721, (2_000_000, 50): 3638510322,
    (500_000, 5): 1708437238, (500_000, 50): 1255775320,
}
FLIGHT_CFG = {"requests": 10_000, "keys": 100, "load_ms": 100}
CLIENT_TIMEOUT_S = 600

PROFILES = {
    "quick": {"matrix": "1,6", "reps": 3, "mixes": "read", "parts": "hits,flight"},
    "full": {"matrix": "1,2,4,6", "reps": 5, "mixes": "read,write", "parts": "hits,flight"},
}

FLOAT_FIELDS = {"compute_ms", "phase_cpu_ms", "cpu_ms", "wall_ms", "peak_rss_mb"}
INT_FIELDS = {"cores", "rep", "ops", "workers", "loads"}


def mix32(x: int) -> int:
    m = 0xFFFFFFFF
    x ^= x >> 16
    x = (x * 0x7FEB352D) & m
    x ^= x >> 15
    x = (x * 0x846CA68B) & m
    return x ^ (x >> 16)


def flight_checksum(requests: int, keys: int) -> int:
    return sum(mix32((j % keys) ^ 0xA5A5A5A5) for j in range(requests)) & 0xFFFFFFFF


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
    keys = list(dict.fromkeys((r["part"], r["mix"], r["cores"], r["lang"]) for r in rows))
    out = []
    for part, mix, cores, lang in keys:
        rs = [r for r in rows if (r["part"], r["mix"], r["cores"], r["lang"]) == (part, mix, cores, lang)
              and r["valid"]]
        s = {"part": part, "mix": mix, "cores": cores, "lang": lang, "valid": len(rs)}
        out.append(s)
        if not rs:
            continue
        times = [r["compute_ms"] for r in rs]
        ms = statistics.median(times)
        s.update(ms=ms, spread=(max(times) - min(times)) / ms,
                 busy=statistics.median(r["phase_cpu_ms"] for r in rs) / ms,
                 cpu_ms=statistics.median(r["phase_cpu_ms"] for r in rs),
                 rss=statistics.median(r["peak_rss_mb"] for r in rs),
                 workers=statistics.median(r["workers"] for r in rs))
        if part == "hits":
            s.update(ops=rs[0]["ops"], mops=rs[0]["ops"] / ms / 1000)
        else:
            s.update(loads_min=min(r["loads"] for r in rs), loads_max=max(r["loads"] for r in rs))
    base = {(s["mix"], s["lang"]): s["ms"] for s in out if s["valid"] and s["part"] == "hits" and s["cores"] == 1}
    for s in out:
        if s["valid"] and s["part"] == "hits" and (s["mix"], s["lang"]) in base:
            s["speedup"] = base[(s["mix"], s["lang"])] / s["ms"]
    return out


def num(x: float, fmt: str) -> str:
    return format(x, fmt).replace(",", " ")


def markdown_tables(summary: list[dict]) -> str:
    parts = []
    hits = [s for s in summary if s["part"] == "hits"]
    cores = sorted(dict.fromkeys(s["cores"] for s in hits))
    top = max(cores) if cores else 0
    for mix in [m for m in MIXES if any(s["mix"] == m for s in hits)]:
        cell = {(s["cores"], s["lang"]): s for s in hits if s["mix"] == mix and s["valid"]}
        langs = list(dict.fromkeys(s["lang"] for s in hits if s["mix"] == mix))
        langs.sort(key=lambda l: -(cell[(top, l)]["mops"] if (top, l) in cell else 0))
        parts.append(f"#### Попадания: {MIXES[mix]}% записей, {num(KEYS, ',')} ключей, 80% обращений к 1% ключей\n")
        parts.append("| Вариант | " + " | ".join(f"{c} яд., млн оп/с" for c in cores)
                     + f" | Ускорение на {top} | Ядер занято на {top} | Макс. разброс |")
        parts.append("|---|" + "---:|" * (len(cores) + 3))
        for lang in langs:
            ss = [cell.get((c, lang)) for c in cores]
            present = [s for s in ss if s]
            if not present:
                parts.append(f"| {lang} | нет валидных прогонов |")
                continue
            t = cell.get((top, lang))
            row = [lang] + [f"{s['mops']:.2f}" if s else "—" for s in ss]
            row += [f"{t['speedup']:.2f}×" if t and "speedup" in t else "—",
                    f"{t['busy']:.1f}" if t else "—", f"{max(s['spread'] for s in present):.1%}"]
            parts.append("| " + " | ".join(row) + " |")
        parts.append("")

    flight = [s for s in summary if s["part"] == "flight"]
    if flight:
        cfg = FLIGHT_CFG
        parts.append(f"#### Защита от «стада»: {num(cfg['requests'], ',')} одновременных запросов, "
                     f"{cfg['keys']} ключей, загрузка {cfg['load_ms']} мс\n")
        parts.append(f"| Вариант | Загрузок (нужно {cfg['keys']}) | Время, мс | К идеалу | CPU, мс | Ядер | "
                     "Пиковый RSS, МБ | Разброс |")
        parts.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for s in sorted(flight, key=lambda s: s.get("ms", 1e18)):
            if not s["valid"]:
                parts.append(f"| {s['lang']} | нет валидных прогонов |")
                continue
            loads = (num(s["loads_min"], ",") if s["loads_min"] == s["loads_max"]
                     else f"{num(s['loads_min'], ',')}–{num(s['loads_max'], ',')}")
            parts.append(f"| {s['lang']} | {loads} | {num(s['ms'], ',.0f')} | {s['ms'] / cfg['load_ms']:.1f}× | "
                         f"{num(s['cpu_ms'], ',.0f')} | {s['workers']:.0f} | {num(s['rss'], ',.0f')} | "
                         f"{s['spread']:.1%} |")
        parts.append("")
    return "\n".join(parts)


LEGEND = """\
- **млн оп/с** — операций (чтений и записей) в секунду, медиана по прогонам.
- **Ускорение** — время на 1 ядре / время на W ядрах того же варианта; идеал — W.
- **Ядер занято** — CPU-время процесса / время.
- **Загрузок** — сколько раз кэш сходил за значением; у правильного single-flight — ровно по разу на ключ.
  Диапазон — min–max по прогонам.
- **К идеалу** — время / время одной загрузки: все ключи грузятся параллельно, по разу.
- **Разброс** — (max − min) / медиана времени по прогонам (у hits — худший по числу ядер).
"""


def validate(res: dict, part: str, lang: str, ops: int, write_pct: int) -> list[str]:
    problems = []
    if res.get("status") != "ok":
        problems.append(f"status={res.get('status')}")
    if part == "hits":
        if res.get("missing") != 0:
            problems.append(f"missing={res.get('missing')}")
        if (res.get("reads") or 0) + (res.get("writes") or 0) != ops:
            problems.append("reads + writes != ops")
        exp = EXPECTED.get((ops, write_pct))
        if exp is not None and res.get("checksum") != exp:
            problems.append(f"checksum={res.get('checksum')} != {exp}")
        if lang == "python-ft" and res.get("gil") is not False:
            problems.append("free-threaded сборка, но GIL включён")
    else:
        cfg = FLIGHT_CFG
        if res.get("ok") != cfg["requests"]:
            problems.append(f"ok={res.get('ok')} != {cfg['requests']}")
        exp = flight_checksum(cfg["requests"], cfg["keys"])
        if res.get("checksum") != exp:
            problems.append(f"checksum={res.get('checksum')} != {exp}")
    return problems


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser()
    p.add_argument("--profile", choices=list(PROFILES), default="quick")
    p.add_argument("--parts", help="hits,flight")
    p.add_argument("--langs", help=f"через запятую; hits: {','.join(HITS)}; flight: {','.join(FLIGHT)}")
    p.add_argument("--reps", type=int)
    p.add_argument("--matrix", help="числа ядер для hits через запятую, например 1,2,4,6")
    p.add_argument("--mixes", help=f"смеси для hits: {','.join(MIXES)}")
    p.add_argument("--cpus", choices=["auto", "none"], default="none")
    p.add_argument("--client-cpus", help="ядра для клиента, напр. 6-11 (Linux)")
    p.add_argument("--runner-cpus", help="ядра для самого раннера (Linux)")
    p.add_argument("--server-cpus", help="не используется (сервера нет); принимается для совместимости")
    p.add_argument("--report", nargs="+", type=Path, metavar="CSV",
                   help="не мерить, а склеить CSV в markdown-таблицы (вариант берётся из последнего файла с ним)")
    args = p.parse_args()

    if args.report:
        per_file = [(path, load_rows(path)) for path in args.report]
        last = {(r["part"], r["lang"]): path for path, rows in per_file for r in rows}
        print(markdown_tables(summarize([r for path, rows in per_file for r in rows
                                         if last[(r["part"], r["lang"])] == path])))
        return

    prof = PROFILES[args.profile]
    matrix = [int(x) for x in (args.matrix or prof["matrix"]).split(",")]
    mixes = [m for m in (args.mixes or prof["mixes"]).split(",") if m]
    parts = [x for x in (args.parts or prof["parts"]).split(",") if x]
    reps = args.reps or prof["reps"]
    wanted = [l for l in (args.langs or "").split(",") if l]
    unknown = ([l for l in wanted if l not in HITS and l not in FLIGHT] + [m for m in mixes if m not in MIXES]
               + [x for x in parts if x not in PART_CLIENTS])
    if unknown:
        sys.exit(f"неизвестные варианты: {unknown}")
    langs = {part: [l for l in PART_CLIENTS[part] if not wanted or l in wanted] for part in parts}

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
    all_cores = len(pool) if pool else os.cpu_count()
    print(f"Профиль {args.profile}: части={parts} ядра hits={matrix} смеси={mixes} reps={reps}\n"
          f"Ядра клиента: {pool or '—'} ({layout})", flush=True)

    out_dir = ROOT / "results" / f"{dt.date.today()}-{socket.gethostname()}"
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / f"cache-{dt.datetime.now():%H%M%S}.csv"
    versions = runtime_versions()
    if PY_FT.exists():
        versions["python-ft"] = subprocess.run([str(PY_FT), "--version"],
                                               capture_output=True, text=True).stdout.strip()
    machine = {
        "date": dt.datetime.now().isoformat(timespec="seconds"),
        "platform": platform.platform(), "cpu": cpu_model(),
        "cores_logical": psutil.cpu_count(), "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
        "versions": versions, "profile": args.profile, "client_cpus": args.client_cpus,
        "runner_cpus": args.runner_cpus, "cpu_layout": layout, "reps": reps, "parts": parts,
        "matrix": matrix, "mixes": mixes, "langs": langs, "keys": KEYS, "flight": FLIGHT_CFG,
    }
    csv_path.with_suffix(".json").write_text(json.dumps(machine, indent=2), encoding="utf-8")

    # (часть, смесь, ядер, вариант, аргументы клиента, ops)
    plan = []
    if "hits" in parts:
        for mix in mixes:
            for cores in matrix:
                for lang in langs["hits"]:
                    ops = OPS.get(lang, DEFAULT_OPS)
                    plan.append(("hits", mix, cores, lang, ["--part", "hits", "--ops", str(ops), "--keys", str(KEYS),
                                                            "--write-pct", str(MIXES[mix])], ops))
    if "flight" in parts:
        for lang in langs["flight"]:
            plan.append(("flight", "", all_cores, lang,
                         ["--part", "flight", "--requests", str(FLIGHT_CFG["requests"]),
                          "--keys", str(FLIGHT_CFG["keys"]), "--load-ms", str(FLIGHT_CFG["load_ms"])], 0))

    rows = []
    for part, mix, cores, lang, extra, ops in plan:
        cpus = set(pool[:cores]) if pool else None
        for rep in range(reps):
            cmd = PART_CLIENTS[part][lang] + extra
            try:
                res, wall, rss, cpu = run_client(cmd, cpus, timeout_s=CLIENT_TIMEOUT_S)
                problems = validate(res, part, lang, ops, MIXES.get(mix, 0))
            except (RuntimeError, OSError) as e:
                res, wall, rss, cpu, problems = {}, 0.0, 0.0, 0.0, [str(e).splitlines()[0][:200]]
            if problems:
                print(f"!! {part} {lang} {mix} cores={cores}: {'; '.join(problems)}", flush=True)
            rows.append({
                "lang": lang, "part": part, "mix": mix, "cores": cores, "rep": rep, "ops": ops,
                "workers": res.get("workers", ""), "checksum": res.get("checksum", ""),
                "loads": res.get("loads", ""), "compute_ms": res.get("compute_ms", ""),
                "phase_cpu_ms": res.get("phase_cpu_ms", ""), "cpu_ms": round(cpu, 1), "wall_ms": round(wall, 1),
                "peak_rss_mb": round(rss, 1), "valid": not problems,
            })
        print(f"  done {part} {lang} {mix} cores={cores}", flush=True)

    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)

    md = markdown_tables(summarize(load_rows(csv_path)))
    md_path = csv_path.with_suffix(".md")
    md_path.write_text(f"# Сценарий 04: общий кэш\n\n{md}\n{LEGEND}", encoding="utf-8")
    print(f"\nМедианы по {reps} прогонам\n\n{md}")
    print(f"\nCSV:   {csv_path.relative_to(ROOT)}\nОтчёт: {md_path.relative_to(ROOT)}")
    if not all(r["valid"] for r in rows):
        sys.exit(1)


if __name__ == "__main__":
    main()
