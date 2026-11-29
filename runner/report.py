"""Сводка результатов fan-out: консольная таблица и markdown-отчёт.

    python runner/report.py results/<dir>/fanout-HHMMSS.csv            # markdown в stdout
    python runner/report.py results/<dir>/fanout-HHMMSS.csv --console  # таблица для терминала
    python runner/report.py a.csv b.csv                                # склеить прогоны: при совпадении
                                                                       # ячейки (n, C, вариант) побеждает последний

Только стандартная библиотека. Метаданные машины берутся из одноимённого .json
рядом с CSV (если есть).
"""

import csv
import json
import statistics
import sys
from pathlib import Path

INT_FIELDS = {"n", "concurrency", "rep", "warmup_n", "listen_drops", "conns"}
FLOAT_FIELDS = {"elapsed_ms", "wall_ms", "cpu_ms", "phase_cpu_ms", "srv_cpu_ms", "peak_rss_mb"}


def load_rows(csv_path: Path) -> list[dict]:
    rows = []
    with csv_path.open(encoding="utf-8") as f:
        for r in csv.DictReader(f):
            for k in list(r):
                if r[k] == "":
                    r[k] = None
                elif k in INT_FIELDS:
                    r[k] = int(r[k])
                elif k in FLOAT_FIELDS:
                    r[k] = float(r[k])
            r["valid"] = r["valid"] in ("True", True)
            r.setdefault("warmup_n", 0)
            r.setdefault("listen_drops", 0)
            rows.append(r)
    return rows


def summarize(rows: list[dict], delay_ms: float = 50) -> list[dict]:
    """Медианы по (n, concurrency, lang) в порядке появления в CSV."""
    keys = list(dict.fromkeys((r["n"], r["concurrency"], r["lang"]) for r in rows))
    out = []
    for n, c, lang in keys:
        rs = [r for r in rows if (r["n"], r["concurrency"], r["lang"]) == (n, c, lang) and r["valid"]]
        theory = -(-n // c) * delay_ms
        if not rs:
            out.append({"n": n, "c": c, "lang": lang, "theory": theory, "valid": 0})
            continue
        med = lambda key: statistics.median(r[key] for r in rs if r.get(key) is not None)
        els = [r["elapsed_ms"] for r in rs]
        el, wall, cpu, srv = statistics.median(els), med("wall_ms"), med("cpu_ms"), med("srv_cpu_ms")
        # У warm-вариантов Java клиент сам сообщает CPU основной фазы, без прогрева.
        phase = med("phase_cpu_ms") if rs[0].get("phase_cpu_ms") is not None else cpu
        total_req = n + (rs[0].get("warmup_n") or 0)
        out.append({
            "n": n, "c": c, "lang": lang, "theory": theory, "valid": len(rs),
            "elapsed": el, "overhead": el / theory - 1, "spread": (max(els) - min(els)) / el,
            "cli_cores": cpu / wall, "cli_us": phase * 1000 / n,
            "srv_cores": srv / wall, "srv_us": srv * 1000 / total_req,
            "rss": med("peak_rss_mb"),
            "drops": med("listen_drops") if any(r.get("listen_drops") is not None for r in rs) else 0,
        })
    return out


def console(summary: list[dict]) -> str:
    lines = [f"{'n':>7} {'C':>5} {'lang':24} {'theory':>6} {'elapsed':>8} {'overhd':>7} {'spread':>6} "
             f"{'cli_cores':>9} {'cli_us/req':>10} {'srv_cores':>9} {'srv_us/req':>10} {'RSS,MB':>7} {'drops':>6}"]
    for s in summary:
        if not s["valid"]:
            lines.append(f"{s['n']:>7} {s['c']:>5} {s['lang']:24} {'—':>6} нет валидных прогонов")
            continue
        lines.append(
            f"{s['n']:>7} {s['c']:>5} {s['lang']:24} {s['theory']:>6.0f} {s['elapsed']:>8.0f} "
            f"{s['overhead']:>+7.0%} {s['spread']:>6.1%} {s['cli_cores']:>9.1f} {s['cli_us']:>10.1f} "
            f"{s['srv_cores']:>9.1f} {s['srv_us']:>10.1f} {s['rss']:>7.1f} {s['drops']:>6.0f}")
    return "\n".join(lines)


def markdown_tables(summary: list[dict]) -> str:
    parts = []
    for n, c in dict.fromkeys((s["n"], s["c"]) for s in summary):
        group = [s for s in summary if (s["n"], s["c"]) == (n, c)]
        theory = group[0]["theory"]
        parts.append(f"#### N = {n:,} · лимит {c:,} · идеальный минимум {theory:,.0f} мс\n".replace(",", " "))
        parts.append("| Вариант | Время, мс | К минимуму | Разброс | CPU клиента, мкс/запрос "
                     "| Ядер клиента | Ядер сервера | RSS, МБ |")
        parts.append("|---|---:|---:|---:|---:|---:|---:|---:|")
        for s in sorted(group, key=lambda s: (not s["valid"], s.get("elapsed", 0))):
            if not s["valid"]:
                parts.append(f"| {s['lang']} | — | — | — | — | — | — | — |")
                continue
            parts.append(
                f"| {s['lang']} | {s['elapsed']:,.0f} | {s['overhead']:+.0%} | {s['spread']:.1%} "
                f"| {s['cli_us']:.1f} | {s['cli_cores']:.1f} | {s['srv_cores']:.1f} | {s['rss']:,.0f} |"
                .replace(",", " "))
        parts.append("")
    return "\n".join(parts)


def machine_block(machine: dict | None) -> str:
    if not machine:
        return ""
    v = machine.get("versions", {})
    lines = [
        f"- **CPU:** {machine.get('cpu') or '?'}, логических ядер: {machine.get('cores_logical')}, "
        f"RAM: {machine.get('ram_gb')} ГБ",
        f"- **ОС:** {machine.get('platform')}",
        f"- **Ядра:** сервер `{machine.get('server_cpus') or '—'}`, клиент `{machine.get('client_cpus') or '—'}`, "
        f"раннер `{machine.get('runner_cpus') or '—'}`",
        f"- **Рантаймы:** {v.get('go')}, {v.get('rustc')}, {v.get('java')}, {v.get('python')}",
        f"- **Прогонов на точку:** {machine.get('reps')}, задержка mock-сервера: {machine.get('delay')}",
    ]
    return "\n".join(lines) + "\n"


LEGEND = """\
- **Время** — медиана `elapsed_ms`: от старта первой задачи до завершения последней, без старта рантайма.
- **К минимуму** — превышение над `ceil(N / лимит) × задержка`.
- **Разброс** — (max − min) / медиана по прогонам.
- **CPU клиента** — user+system время клиента на один запрос (у `*-warm` — без фазы прогрева).
- **Ядер клиента / сервера** — CPU-время / wall-время: сколько ядер реально было занято.
- **RSS** — пиковая резидентная память клиента.
"""


def markdown(summary: list[dict], machine: dict | None = None, title: str = "Fan-out: результаты") -> str:
    return f"# {title}\n\n{machine_block(machine)}\n{markdown_tables(summary)}\n{LEGEND}"


def write_report(csv_path: Path, machine: dict | None, delay_ms: float) -> Path:
    md_path = csv_path.with_suffix(".md")
    md_path.write_text(markdown(summarize(load_rows(csv_path), delay_ms), machine), encoding="utf-8")
    return md_path


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")
    paths = [Path(a) for a in sys.argv[1:] if not a.startswith("--")]
    if not paths:
        sys.exit(__doc__)
    cells: dict[tuple, dict] = {}
    for csv_path in paths:
        meta_path = csv_path.with_suffix(".json")
        machine = json.loads(meta_path.read_text(encoding="utf-8")) if meta_path.exists() else None
        delay_ms = float(str((machine or {}).get("delay", "50ms")).removesuffix("ms"))
        for s in summarize(load_rows(csv_path), delay_ms):
            cells[(s["n"], s["c"], s["lang"])] = s
    summary = list(cells.values())
    print(console(summary) if "--console" in sys.argv else markdown_tables(summary))


if __name__ == "__main__":
    main()
