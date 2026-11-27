# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8", "psutil>=5.9"]
# ///
"""Графики сценариев 02 и 03 для README и статьи.

    uv run runner/charts.py --sleepers results/<dir>/sleepers.csv --cpu results/<dir>/cpu.csv [--title "..."]

Рядом с CSV появятся <имя>-memory.png (сценарий 02: память на ждущую задачу) и <имя>-speedup.png
(сценарий 03: ускорение на всех ядрах клиента, крупные и мелкие задачи). Любой из двух CSV можно
не указывать. run.sh вызывает скрипт после каждого из этих сценариев.
"""

import argparse
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.patches import Patch  # noqa: E402
from matplotlib.ticker import FixedLocator, NullLocator  # noqa: E402

sys.path.insert(0, str(Path(__file__).parent))
import cpu as cpu_runner  # noqa: E402
import sleepers as sleepers_runner  # noqa: E402

SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_2 = "#52514e"
MUTED = "#898781"
GRID = "#e4e3df"
BLUE, ORANGE, AQUA = "#2a78d6", "#eb6834", "#1baf7a"

# Сценарий 02: какие варианты показывать и к какой модели они относятся.
MEMORY_KIND = {
    "csharp": "stackless", "kotlin": "stackless", "node": "stackless", "rust": "stackless",
    "python": "stackless", "java": "stackful", "go": "stackful", "elixir": "stackful",
    "java-platform": "os",
}
MEMORY_LABEL = {
    "csharp": "C# · async-метод", "kotlin": "Kotlin · корутина", "node": "Node.js · async-функция",
    "rust": "Rust · задача tokio", "python": "Python · задача asyncio", "java": "Java · virtual thread",
    "go": "Go · горутина", "elixir": "Elixir · процесс BEAM", "java-platform": "Java · поток ОС",
}
KIND_COLOR = {"stackless": BLUE, "stackful": ORANGE, "os": AQUA}
KIND_NAME = {"stackless": "без своего стека (машина состояний)",
             "stackful": "со своим стеком", "os": "поток ОС"}

CPU_LABEL = {
    "cpp": "C++ · std::thread", "go": "Go · горутины", "rust": "Rust · rayon",
    "java": "Java · parallel()", "java-vt": "Java · virtual threads", "kotlin": "Kotlin · async",
    "csharp": "C# · Parallel.For", "node": "Node.js · worker_threads",
    "elixir": "Elixir · async_stream", "elixir-workers": "Elixir · W процессов",
    "python": "Python · потоки (GIL)", "python-ft": "Python 3.14t · потоки",
    "python-procs": "Python · процессы", "python-procs-chunk": "Python · процессы + chunksize",
}


def style(ax):
    ax.set_facecolor(SURFACE)
    for side in ("top", "right", "left"):
        ax.spines[side].set_visible(False)
    ax.spines["bottom"].set_color(GRID)
    ax.tick_params(colors=INK_2, length=0, labelsize=10.5)
    ax.grid(axis="x", color=GRID, linewidth=1)
    ax.set_axisbelow(True)


# Шапка (заголовок, подзаголовок, легенда) и подвал — фиксированной высоты в дюймах,
# чтобы не наезжать на график при любом числе строк.
HEAD_IN, FOOT_IN = 1.25, 0.6


def figure(rows: int, row_in: float, extra_top_in: float = 0.0):
    h = rows * row_in + HEAD_IN + extra_top_in + FOOT_IN + 0.35
    fig, ax = plt.subplots(figsize=(11, h), dpi=100)
    fig.patch.set_facecolor(SURFACE)
    fig.subplots_adjust(top=1 - (HEAD_IN + extra_top_in) / h, bottom=FOOT_IN / h)
    return fig, ax


def at(fig, inches_from_top: float) -> float:
    return 1 - inches_from_top / fig.get_figheight()


def header(fig, title, subtitle):
    fig.text(0.012, at(fig, 0.12), title, ha="left", va="top", color=INK, fontsize=14, fontweight="bold")
    fig.text(0.012, at(fig, 0.45), subtitle, ha="left", va="top", color=INK_2, fontsize=10.5)


def footer(fig, text):
    if text:
        fig.text(0.012, 0.12 / fig.get_figheight(), text, ha="left", va="bottom", color=MUTED, fontsize=9.5)


def fmt_bytes(b: float) -> str:
    if b < 1024:
        return f"{b:.0f} Б"
    kb = b / 1024
    return f"{kb:.0f} КБ" if kb == int(kb) else f"{kb:.1f} КБ".replace(".", ",")


def memory_chart(csv_path: Path, out: Path, footnote: str):
    summary = sleepers_runner.summarize(sleepers_runner.load_rows(csv_path))
    cell = {(s["n"], s["lang"]): s for s in summary if s["valid"]}
    if not cell:
        print(f"{csv_path}: нет валидных прогонов — график памяти пропущен")
        return
    # Каждый вариант — на самом большом N, где он есть (потоки ОС мерятся только до 100 000).
    top_n = max(n for n, _ in cell)
    rows, notes = [], {}
    for lang, kind in MEMORY_KIND.items():
        ns = [n for n, l in cell if l == lang]
        if not ns:
            continue
        n = max(ns)
        label = MEMORY_LABEL[lang].rstrip(" ¹")
        if n < top_n:
            label += " " + notes.setdefault(n, "¹²³"[len(notes)])
        rows.append((label, kind, cell[(n, lang)]["bytes"]))
    rows.sort(key=lambda r: r[2])
    note = "   ".join(f"{m} на N = {n:,}".replace(",", " ") for n, m in notes.items())

    fig, ax = figure(len(rows), 0.46)
    fig.subplots_adjust(left=0.24, right=0.93)
    style(ax)
    y = range(len(rows))
    ax.barh(list(y), [r[2] for r in rows], height=0.56, color=[KIND_COLOR[r[1]] for r in rows], lw=0)
    for i, (_, _, b) in enumerate(rows):
        ax.text(b * 1.08, i, fmt_bytes(b), va="center", ha="left", color=INK, fontsize=10.5)
    ax.set_yticks(list(y))
    ax.set_yticklabels([r[0] for r in rows], color=INK, fontsize=11)
    ax.invert_yaxis()
    ax.set_xscale("log")
    ax.set_xlim(80, 60_000)
    ticks = [100, 300, 1024, 3 * 1024, 10 * 1024, 30 * 1024]
    ax.xaxis.set_major_locator(FixedLocator(ticks))
    ax.xaxis.set_minor_locator(NullLocator())
    ax.set_xticklabels([fmt_bytes(t) for t in ticks])
    used = [k for k in KIND_NAME if any(r[1] == k for r in rows)]
    fig.legend(handles=[Patch(color=KIND_COLOR[k], label=KIND_NAME[k]) for k in used],
               loc="upper left", bbox_to_anchor=(0.005, at(fig, 0.72)), ncol=len(used), frameon=False,
               fontsize=10, labelcolor=INK_2, handlelength=1.2, columnspacing=1.6)
    header(fig, "Сколько памяти занимает одна ждущая задача",
           f"Прирост RSS процесса на задачу, N = {format(top_n, ',').replace(',', ' ')} задач, "
           "ждущих общий сигнал; шкала логарифмическая")
    footer(fig, "   ".join(x for x in (note, footnote) if x))
    fig.savefig(out, facecolor=SURFACE)
    print(out)


def speedup_chart(csv_path: Path, out: Path, footnote: str):
    summary = cpu_runner.summarize(cpu_runner.load_rows(csv_path))
    top = max((s["cores"] for s in summary if s["valid"]), default=0)
    # Ускорение считается от крупных задач на одном ядре — без этого прогона графика нет.
    cell = {(s["grain"], s["lang"]): s for s in summary
            if s["valid"] and s["cores"] == top and "speedup" in s}
    if top < 2 or not any(g == "coarse" for g, _ in cell):
        print(f"{csv_path}: нужны крупные задачи на 1 ядре и на нескольких — график ускорения пропущен")
        return
    langs = [l for l in CPU_LABEL if ("coarse", l) in cell]
    langs += sorted({l for g, l in cell if g == "coarse"} - set(langs))
    get = lambda g, l: cell[(g, l)]["speedup"] if (g, l) in cell else None
    rows = [(CPU_LABEL.get(l, l), get("coarse", l), get("fine", l)) for l in langs]
    has_fine = any(r[2] is not None for r in rows)
    rows.sort(key=lambda r: -max(r[1], r[2] or 0))

    fig, ax = figure(len(rows), 0.42, extra_top_in=0.3)
    fig.subplots_adjust(left=0.25, right=0.82)
    style(ax)
    ax.axvline(top, color=MUTED, lw=1)
    ax.text(top, -0.9, f"идеал {top}×", ha="center", va="bottom", color=INK_2, fontsize=10)
    f = lambda v: f"{v:.2f}×".replace(".", ",") if v is not None else "—"
    for i, (_, coarse, fine) in enumerate(rows):
        ax.scatter([coarse], [i], s=150, color=BLUE, edgecolor=SURFACE, linewidth=2, zorder=3)
        if fine is not None:
            ax.plot([coarse, fine], [i, i], color=GRID, lw=2.5, solid_capstyle="round", zorder=1)
            ax.scatter([fine], [i], s=60, color=ORANGE, edgecolor=SURFACE, linewidth=1.5, zorder=4)
        text = f"{f(coarse)} → {f(fine)}" if has_fine else f(coarse)
        ax.text(top + 0.45, i, text, va="center", ha="left", color=INK, fontsize=10.5)
    ax.set_yticks(range(len(rows)))
    ax.set_yticklabels([r[0] for r in rows], color=INK, fontsize=11)
    ax.set_ylim(len(rows) - 0.4, -1.1)
    ax.set_xlim(0, top + 0.3)
    ax.set_xticks(range(0, top + 1))
    ax.set_xticklabels([f"{t}×" for t in range(0, top + 1)])
    if has_fine:
        ax.text(top + 0.45, -0.9, "крупные → мелкие", ha="left", va="bottom", color=INK_2, fontsize=10,
                transform=ax.transData, clip_on=False)
    handles = [Line2D([], [], marker="o", ls="", color=BLUE, markersize=11, label="1 000 задач по ~2,5 мс")]
    if has_fine:
        handles.append(Line2D([], [], marker="o", ls="", color=ORANGE, markersize=7,
                              label="100 000 задач по ~25 мкс"))
    fig.legend(handles=handles, loc="upper left", bbox_to_anchor=(0.005, at(fig, 0.72)), ncol=2, frameon=False,
               fontsize=10, labelcolor=INK_2)
    header(fig, f"Во сколько раз {top} ядер быстрее одного",
           "Одна и та же CPU-работа крупными и мелкими задачами; база — крупные задачи на одном ядре")
    footer(fig, footnote)
    fig.savefig(out, facecolor=SURFACE)
    print(out)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--sleepers", type=Path, help="CSV сценария 02")
    ap.add_argument("--cpu", type=Path, help="CSV сценария 03")
    ap.add_argument("--title", default="", help="подпись внизу: стенд и методика")
    args = ap.parse_args()
    if not (args.sleepers or args.cpu):
        ap.error("укажите --sleepers и/или --cpu")
    if args.sleepers:
        memory_chart(args.sleepers, args.sleepers.with_name(args.sleepers.stem + "-memory.png"), args.title)
    if args.cpu:
        speedup_chart(args.cpu, args.cpu.with_name(args.cpu.stem + "-speedup.png"), args.title)


if __name__ == "__main__":
    main()
