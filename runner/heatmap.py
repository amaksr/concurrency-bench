# /// script
# requires-python = ">=3.11"
# dependencies = ["matplotlib>=3.8"]
# ///
"""Тепловая карта fan-out: язык × конфигурация (N, конкурентность).

    uv run runner/heatmap.py results/<dir>/fanout-A.csv [fanout-B.csv ...] [-o out.png]

Если одна и та же клетка (lang, n, c) есть в нескольких CSV, берётся из более позднего файла.
Две панели:
  1) время относительно теоретического минимума ceil(N/C) * delay, в % (100% = идеал);
  2) CPU клиента на запрос, мкс.
Цвет — одна шкала (светлее = лучше), логарифмическая; число в клетке — само значение.
"""

import argparse
import math
import sys
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib.colors import LinearSegmentedColormap, LogNorm

sys.path.insert(0, str(Path(__file__).parent))
from report import load_rows, summarize  # noqa: E402

LANG_ORDER = [
    "go", "rust", "rust-spawn",
    "java", "java-warm", "java-apache", "java-apache-warm",
    "java-xmx512m", "java-apache-warm-xmx512m",
    "kotlin-warm", "kotlin-ktor-warm", "csharp", "csharp-warm", "csharp-aot", "node", "node-undici", "node-http",
    "elixir-warm", "elixir-stream-warm",
    "python", "python-uvloop",
]

SURFACE = "#fcfcfb"
INK = "#0b0b0b"
INK_2 = "#52514e"
MUTED = "#898781"
EMPTY = "#eeede9"
BLUE = LinearSegmentedColormap.from_list(
    "blue", ["#eef5fd", "#b7d3f6", "#6da7ec", "#2a78d6", "#184f95", "#0d366b"])
ORANGE = LinearSegmentedColormap.from_list(
    "orange", ["#fdf1ea", "#f8c7ad", "#f2955f", "#eb6834", "#b8461b", "#7a2a0b"])


def k(n: int) -> str:
    return f"{n // 1000}K" if n >= 1000 else str(n)


def collect(csv_paths: list[Path], delay_ms: float):
    cells = {}
    for p in csv_paths:  # более поздний файл перезаписывает
        for s in summarize(load_rows(p), delay_ms):
            if s.get("valid"):
                cells[(s["lang"], s["n"], s["c"])] = s
    configs = sorted({(n, c) for _, n, c in cells}, key=lambda x: (x[0], x[1]))
    langs = [l for l in LANG_ORDER if any(key[0] == l for key in cells)]
    langs += sorted({key[0] for key in cells} - set(langs))
    return cells, langs, configs


def panel(ax, cells, langs, configs, value, label, cmap, norm, title, subtitle, ylabels=True):
    ax.set_facecolor(SURFACE)
    for i, lang in enumerate(langs):
        for j, (n, c) in enumerate(configs):
            s = cells.get((lang, n, c))
            # 2px «зазор» поверхности между клетками
            x, y, w, h = j + 0.03, i + 0.04, 0.94, 0.92
            if s is None:
                ax.add_patch(plt.Rectangle((x, y), w, h, color=EMPTY, lw=0))
                ax.text(j + 0.5, i + 0.5, "—", ha="center", va="center", color=MUTED, fontsize=11)
                continue
            v = value(s)
            rgba = cmap(norm(v))
            ax.add_patch(plt.Rectangle((x, y), w, h, color=rgba, lw=0))
            lum = 0.2126 * rgba[0] + 0.7152 * rgba[1] + 0.0722 * rgba[2]
            ax.text(j + 0.5, i + 0.5, label(v), ha="center", va="center",
                    color="white" if lum < 0.5 else INK, fontsize=11.5, fontweight="bold")
    ax.set_xlim(0, len(configs))
    ax.set_ylim(len(langs), 0)
    ax.set_xticks([j + 0.5 for j in range(len(configs))])
    ax.set_xticklabels([f"N={k(n)}\nC={k(c)}" for n, c in configs], color=INK_2, fontsize=10.5)
    ax.xaxis.tick_top()
    ax.set_yticks([i + 0.5 for i in range(len(langs))])
    ax.set_yticklabels(langs if ylabels else [], color=INK, fontsize=11, family="monospace")
    ax.tick_params(length=0)
    for sp in ax.spines.values():
        sp.set_visible(False)
    ax.set_title(title, loc="left", color=INK, fontsize=13.5, fontweight="bold", pad=56)
    # Подзаголовок — в пунктах от верха панели, чтобы не зависеть от числа строк.
    ax.annotate(subtitle, xy=(0, 1), xycoords="axes fraction", xytext=(0, 38),
                textcoords="offset points", color=INK_2, fontsize=10, va="bottom")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("csv", nargs="+", type=Path)
    ap.add_argument("-o", "--out", type=Path)
    ap.add_argument("--delay", type=float, default=50, help="задержка mock-сервера, мс")
    ap.add_argument("--title", default="")
    args = ap.parse_args()

    cells, langs, configs = collect(args.csv, args.delay)
    out = args.out or args.csv[-1].with_name(args.csv[-1].stem + "-heatmap.png")

    eff = lambda s: s["theory"] / s["elapsed"] * 100       # % от идеала
    cpu = lambda s: s["cli_us"]                             # мкс CPU клиента на запрос
    effs = [eff(s) for s in cells.values()]
    cpus = [cpu(s) for s in cells.values()]

    fig_h = 1.35 + 0.42 * len(langs)
    fig, (a1, a2) = plt.subplots(1, 2, figsize=(15.6, fig_h), dpi=100,
                                 gridspec_kw={"wspace": 0.06})
    fig.patch.set_facecolor(SURFACE)

    # Эффективность: 100% светлое, 0% тёмное. Степень < 1 растягивает зону 70–100%,
    # иначе 96% и 84% неотличимы по цвету.
    panel(a1, cells, langs, configs, eff,
          lambda v: f"{v:.0f}%" if v >= 10 else f"{v:.1f}%",
          lambda x: BLUE(x), lambda v: (max(0.0, 100 - v) / 100) ** 0.6,
          "Скорость: % от теоретического минимума",
          f"100% = ceil(N/C) × {args.delay:g} мс; светлее — лучше")

    cpu_norm = LogNorm(vmin=max(min(cpus) * 0.8, 1), vmax=max(cpus))
    panel(a2, cells, langs, configs, cpu,
          lambda v: f"{v:.0f}" if v >= 10 else f"{v:.1f}",
          lambda x: ORANGE(x), cpu_norm,
          "Цена: CPU клиента на запрос, мкс",
          "светлее — дешевле; при N=1K доминирует старт рантайма", ylabels=False)

    if args.title:
        fig.text(0.01, 0.04, args.title, ha="left", va="top", color=MUTED, fontsize=10)
    fig.savefig(out, facecolor=SURFACE, bbox_inches="tight", pad_inches=0.25)
    print(out)


if __name__ == "__main__":
    main()
