# /// script
# requires-python = ">=3.11"
# dependencies = ["psutil>=5.9"]
# ///
"""Раннер сценария 01-fanout.

    uv run runner/fanout.py --profile quick --cpus auto   # ~3 мин
    uv run runner/fanout.py --profile full --cpus auto    # ~30 мин, как в README
    uv run runner/fanout.py --langs go,rust --matrix 10000x1000 --reps 3
    uv run runner/fanout.py --check                       # только проверки корректности

Для каждого прогона: сброс /stats -> запуск клиента -> wall time, CPU клиента
и сервера, пиковый RSS -> сверка с /stats mock-сервера.
Результаты: results/<дата>-<хост>/fanout-HHMMSS.{csv,json,md}.
"""

import argparse
import csv
import datetime as dt
import json
import os
import platform
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import psutil

import report

ROOT = Path(__file__).resolve().parent.parent
EXE = ".exe" if sys.platform == "win32" else ""
PY_VENV = ROOT / "scenarios/01-fanout/python/.venv" / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")

JAVA = ["java", "--enable-preview", "-cp",
        f"{ROOT / 'bin/java/classes'}{os.pathsep}{ROOT / 'bin/java/lib'}{os.sep}*", "Main"]
# Прогрев JIT: столько запросов клиент делает до замера (они видны серверу,
# раннер учитывает их при валидации). Время и CPU клиента — только основной фазы.
JAVA_WARMUP_N = 10_000
# В Docker-образе — bin/node (main.mjs + node_modules), при локальной сборке — исходники.
NODE_MAIN = next((p for p in (ROOT / "bin/node/main.mjs", ROOT / "scenarios/01-fanout/node/main.mjs")
                  if p.exists()), ROOT / "bin/node/main.mjs")

# Elixir — mix release со своим ERTS; флаги BEAM (busy wait выключен) — в rel/vm.args.eex.
ELIXIR = [str(ROOT / f"bin/elixir/bin/fanout{'.bat' if sys.platform == 'win32' else ''}"), "eval", "Fanout.main"]

KOTLIN = ["java", "-cp",
          f"{ROOT / 'bin/kotlin/classes'}{os.pathsep}{ROOT / 'bin/kotlin/lib'}{os.sep}*", "MainKt"]

CLIENTS = {
    "go": [str(ROOT / f"bin/fanout-go{EXE}")],
    "java": JAVA + ["--http", "jdk"],
    "java-warm": JAVA + ["--http", "jdk", "--warmup-n", str(JAVA_WARMUP_N)],
    "java-apache": JAVA + ["--http", "apache"],
    "java-apache-warm": JAVA + ["--http", "apache", "--warmup-n", str(JAVA_WARMUP_N)],
    # Kotlin — только прогретые: холодный старт у него тот же, что у Java (JVM и JIT общие).
    "kotlin-warm": KOTLIN + ["--http", "jdk", "--warmup-n", str(JAVA_WARMUP_N)],
    "kotlin-ktor-warm": KOTLIN + ["--http", "ktor", "--warmup-n", str(JAVA_WARMUP_N)],
    # Elixir — только прогретый (пул соединений Finch); JIT у BEAM компилирует при загрузке.
    "elixir-warm": ELIXIR + ["--warmup-n", str(JAVA_WARMUP_N)],
    "elixir-stream-warm": ELIXIR + ["--mode", "stream", "--warmup-n", str(JAVA_WARMUP_N)],
    "python": [str(PY_VENV), str(ROOT / "scenarios/01-fanout/python/main.py")],
    "rust": [str(ROOT / f"bin/fanout-rust{EXE}")],
    "csharp": [str(ROOT / f"bin/csharp/fanout-csharp{EXE}")],
    "csharp-warm": [str(ROOT / f"bin/csharp/fanout-csharp{EXE}"), "--warmup-n", str(JAVA_WARMUP_N)],
    "csharp-aot": [str(ROOT / f"bin/csharp-aot/fanout-csharp{EXE}")],
    "node": ["node", str(NODE_MAIN), "--http", "fetch"],
    "node-undici": ["node", str(NODE_MAIN), "--http", "undici"],
    "node-http": ["node", str(NODE_MAIN), "--http", "http"],
}
CLIENTS["rust-spawn"] = CLIENTS["rust"] + ["--mode", "spawn"]
if sys.platform != "win32":
    CLIENTS["python-uvloop"] = CLIENTS["python"] + ["--uvloop"]
# Без -Xmx JVM берёт до 1/4 RAM под хип и не торопится собирать мусор —
# RSS тогда отражает щедрость JVM, а не потребность. Эти варианты — с ограничением.
for _base in ("java", "java-apache-warm"):
    CLIENTS[f"{_base}-xmx512m"] = ["java", "-Xmx512m"] + CLIENTS[_base][1:]
PROFILES = {
    # Быстрая проверка на своём железе: ~3 минуты.
    "quick": {
        "matrix": "1000x100,10000x1000",
        "reps": 3,
        "langs": ["go", "rust", "rust-spawn", "java", "java-apache-warm", "kotlin-warm", "csharp", "node-undici", "elixir-warm",
                  "python"],
    },
    # Всё, что опубликовано в README: ~30 минут.
    "full": {
        "matrix": "1000x100,10000x1000,100000x1000,100000x10000",
        "reps": 5,
        "langs": ["go", "rust", "rust-spawn", "java", "java-warm", "java-apache", "java-apache-warm",
                  "java-xmx512m", "java-apache-warm-xmx512m", "kotlin-warm", "kotlin-ktor-warm",
                  "csharp", "csharp-warm", "csharp-aot",
                  "node", "node-undici", "node-http", "elixir-warm", "elixir-stream-warm",
                  "python", "python-uvloop"],
    },
}


def listen_drops() -> int:
    """TcpExt ListenDrops из /proc/net/netstat (Linux): SYN, отброшенные из-за полной
    очереди входящих соединений. Счётчик на сетевой namespace, т.е. на контейнер."""
    try:
        lines = Path("/proc/net/netstat").read_text().splitlines()
    except OSError:
        return 0
    for head, vals in zip(lines[::2], lines[1::2]):
        if head.startswith("TcpExt:"):
            return int(dict(zip(head.split()[1:], vals.split()[1:])).get("ListenDrops", 0))
    return 0


def time_wait_count() -> int:
    """Сколько TCP-сокетов в TIME_WAIT (Linux). Каждый прогон с 10K соединений оставляет
    10K клиентских сокетов на 60 с; когда эфемерные порты кончаются, connect() ищет
    свободный порт среди занятых и клиент платит за это секундами системного CPU."""
    n = 0
    for f in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            with open(f) as fh:
                next(fh, None)
                n += sum(1 for line in fh if line.split(maxsplit=4)[3] == "06")
        except OSError:
            pass
    return n


def ephemeral_ports() -> int:
    try:
        lo, hi = map(int, Path("/proc/sys/net/ipv4/ip_local_port_range").read_text().split())
        return hi - lo + 1
    except (OSError, ValueError):
        return 0


def wait_time_wait(limit: int) -> None:
    """Не начинать прогон, пока TIME_WAIT занимает больше limit портов (максимум 90 с)."""
    t0 = time.time()
    while time_wait_count() > limit and time.time() - t0 < 90:
        time.sleep(1)


def http(url: str, method: str = "GET") -> dict:
    req = urllib.request.Request(url, method=method)
    with urllib.request.urlopen(req, timeout=5) as r:
        body = r.read()
    return json.loads(body) if body else {}


def run_client(cmd: list[str], cpus: set[int] | None = None,
               timeout_s: float | None = None) -> tuple[dict, float, float, float]:
    """Возвращает (json клиента, wall_ms, peak_rss_mb, cpu_ms).

    cpu_ms — user+system время клиента. На Linux берётся точно из rusage
    (os.wait4), на Windows — последний опрос psutil (погрешность до 5 мс).
    cpus — привязка клиента к ядрам (только Linux, наследуется всеми его потоками).
    timeout_s — убить зависшего клиента (тогда JSON нет и вылетит RuntimeError).
    """
    preexec = (lambda: os.sched_setaffinity(0, cpus)) if cpus else None
    start = time.perf_counter()
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                            preexec_fn=preexec)
    ps = psutil.Process(proc.pid)
    peak, cpu_s = 0, 0.0
    use_wait4 = hasattr(os, "wait4")
    while True:
        if use_wait4:
            pid, status, ru = os.wait4(proc.pid, os.WNOHANG)
            if pid:
                cpu_s = ru.ru_utime + ru.ru_stime
                proc.returncode = os.waitstatus_to_exitcode(status)
                break
        elif proc.poll() is not None:
            break
        try:
            procs = [ps] + ps.children(recursive=True)
            peak = max(peak, sum(p.memory_info().rss for p in procs))
            if not use_wait4:
                cpu_s = sum(p.cpu_times().user + p.cpu_times().system for p in procs)
        except psutil.NoSuchProcess:
            pass
        if timeout_s and time.perf_counter() - start > timeout_s:
            proc.kill()
        time.sleep(0.005)
    wall_ms = (time.perf_counter() - start) * 1000
    out, err = proc.communicate()
    lines = [l for l in out.splitlines() if l.startswith("{")]
    if not lines:
        raise RuntimeError(f"{cmd[0]}: no JSON output\nstdout={out}\nstderr={err}")
    return json.loads(lines[-1]), wall_ms, peak / 2**20, cpu_s * 1000


def cpu_list(spec: str) -> list[int]:
    """'0-5,12' -> [0, 1, 2, 3, 4, 5, 12]"""
    cpus: list[int] = []
    for part in spec.strip().split(","):
        lo, _, hi = part.partition("-")
        cpus.extend(range(int(lo), int(hi or lo) + 1))
    return cpus


def parse_cpus(spec: str | None) -> set[int] | None:
    """Привязка работает только на Linux; на других ОС флаг игнорируется."""
    if not spec:
        return None
    if not hasattr(os, "sched_setaffinity"):
        print(f"(привязка к ядрам '{spec}' не поддерживается на этой ОС — игнорирую)")
        return None
    return set(cpu_list(spec))


def auto_layout() -> tuple[str | None, str | None, str | None, str]:
    """Раскладка по ядрам из топологии: физические ядра делятся пополам между
    mock-сервером и клиентом, раннер — на SMT-соседе первого ядра (или на
    отдельном ядре, если SMT нет). Возвращает (server, client, runner, описание)."""
    if not hasattr(os, "sched_getaffinity"):
        return None, None, None, "без привязки к ядрам (не Linux)"
    allowed = set(os.sched_getaffinity(0))
    cores: dict[int, list[int]] = {}  # первый поток ядра -> все потоки ядра
    for cpu in sorted(allowed):
        try:
            sib = Path(f"/sys/devices/system/cpu/cpu{cpu}/topology/thread_siblings_list").read_text()
            siblings = sorted(c for c in cpu_list(sib) if c in allowed)
        except (OSError, ValueError):
            siblings = [cpu]
        cores.setdefault(siblings[0], siblings)
    primaries = sorted(cores)
    if len(primaries) < 4:
        return None, None, None, f"без привязки: всего {len(primaries)} физ. ядра"
    spare = [t for p in primaries for t in cores[p][1:]]
    if spare:
        runner, usable = spare[0], primaries
    else:
        runner, usable = primaries[-1], primaries[:-1]
    half = len(usable) // 2
    server, client = usable[:half], usable[half:]
    fmt = lambda xs: ",".join(map(str, xs))
    desc = (f"{len(primaries)} физ. ядер{' (SMT)' if spare else ''}: сервер {len(server)}, "
            f"клиент {len(client)}, раннер на CPU {runner}; SMT-соседи сервера и клиента не используются")
    return fmt(server), fmt(client), str(runner), desc


def cpu_model() -> str:
    try:
        for line in Path("/proc/cpuinfo").read_text().splitlines():
            if line.startswith("model name"):
                return line.split(":", 1)[1].strip()
    except OSError:
        pass
    return platform.processor() or "?"


def runtime_versions() -> dict:
    def first_line(cmd: list[str]) -> str:
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            return (r.stdout or r.stderr).strip().splitlines()[0]
        except (OSError, IndexError, subprocess.TimeoutExpired):
            return "?"
    return {
        "java": first_line(["java", "-version"]),
        "python": first_line([str(PY_VENV), "--version"]),
        # В Docker-образе есть только бинарники; версии тулчейнов прокидывает Dockerfile.
        "go": os.environ.get("BENCH_GO_VERSION") or first_line(["go", "version"]),
        "rustc": os.environ.get("BENCH_RUST_VERSION") or first_line(["rustc", "--version"]),
        "dotnet": (sdk.read_text().strip() if (sdk := ROOT / "bin/csharp/SDK_VERSION").exists()
                   else first_line(["dotnet", "--version"])),
        "node": first_line(["node", "--version"]),
        "kotlin": os.environ.get("BENCH_KOTLIN_VERSION", "?"),
        "elixir": (v.read_text().strip() if (v := ROOT / "bin/elixir/VERSION").exists()
                   else first_line(["elixir", "--short-version"])),
    }


def validate(res: dict, stats: dict, n: int, c: int, expect: str) -> list[str]:
    problems = []
    warmup = res.get("warmup_n", 0)  # прогревочные запросы клиента тоже дошли до сервера
    if res["status"] != expect:
        problems.append(f"status={res['status']}, ожидали {expect} ({res.get('error')})")
    if stats["max_inflight"] > c:
        problems.append(f"max_inflight={stats['max_inflight']} > concurrency={c}")
    if expect == "ok" and stats["completed"] != n + warmup:
        problems.append(f"completed={stats['completed']} != n+warmup={n + warmup}")
    if expect != "ok" and stats["requests"] - warmup >= n:
        problems.append(f"fail-fast не сработал: requests={stats['requests'] - warmup} из {n}")
    return problems


def main() -> None:
    sys.stdout.reconfigure(encoding="utf-8")  # консоль Windows по умолчанию cp1252
    p = argparse.ArgumentParser()
    p.add_argument("--profile", choices=list(PROFILES), default="quick",
                   help="набор matrix/reps/langs по умолчанию (явные флаги важнее)")
    p.add_argument("--langs", help=f"через запятую; доступно: {','.join(CLIENTS)}")
    p.add_argument("--reps", type=int)
    p.add_argument("--matrix", help="конфигурации NxC через запятую, например 1000x100,10000x200")
    p.add_argument("--port", type=int, default=18080)
    p.add_argument("--delay", default="50ms")
    p.add_argument("--check", action="store_true", help="только проверки корректности")
    p.add_argument("--cpus", choices=["auto", "none"], default="none",
                   help="auto — разложить сервер/клиент/раннер по ядрам автоматически (Linux)")
    p.add_argument("--server-cpus", help="ядра для mock-server, напр. 0-5 (Linux)")
    p.add_argument("--client-cpus", help="ядра для клиента, напр. 6-11 (Linux)")
    p.add_argument("--runner-cpus", help="ядра для самого раннера (Linux)")
    args = p.parse_args()

    prof = PROFILES[args.profile]
    args.matrix = args.matrix or prof["matrix"]
    args.reps = args.reps or prof["reps"]
    args.langs = args.langs or ",".join(l for l in prof["langs"] if l in CLIENTS)
    layout_desc = "задана вручную" if args.server_cpus or args.client_cpus else "без привязки к ядрам"
    if args.cpus == "auto" and not (args.server_cpus or args.client_cpus):
        args.server_cpus, args.client_cpus, args.runner_cpus, layout_desc = auto_layout()
    print(f"Профиль {args.profile}: matrix={args.matrix} reps={args.reps}\nЯдра: {layout_desc}", flush=True)

    unknown = [l for l in args.langs.split(",") if l not in CLIENTS]
    if unknown:
        sys.exit(f"неизвестные варианты: {unknown}; доступно: {','.join(CLIENTS)}")
    matrix = [tuple(int(x) for x in item.split("x")) for item in args.matrix.split(",")]
    delay_ms = float(args.delay.removesuffix("ms"))
    server_cpus = parse_cpus(args.server_cpus)
    client_cpus = parse_cpus(args.client_cpus)
    runner_cpus = parse_cpus(args.runner_cpus)
    if runner_cpus:
        os.sched_setaffinity(0, runner_cpus)

    langs = [l for l in args.langs.split(",") if l]
    base = f"http://127.0.0.1:{args.port}"
    server = subprocess.Popen(
        [str(ROOT / f"bin/mock-server{EXE}"), "-addr", f"127.0.0.1:{args.port}", "-delay", args.delay],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        preexec_fn=(lambda: os.sched_setaffinity(0, server_cpus)) if server_cpus else None,
    )
    try:
        for _ in range(50):
            try:
                http(f"{base}/stats")
                break
            except OSError:
                time.sleep(0.1)

        server_ps = psutil.Process(server.pid)

        def server_cpu_s() -> float:
            t = server_ps.cpu_times()
            return t.user + t.system

        # Свободных эфемерных портов должно хватать на прогон с запасом (concurrency + лишние
        # соединения). Иначе замер меряет поиск порта в ядре, а не клиента.
        ports = ephemeral_ports()
        tw_limit = max(0, ports - 2 * max(c for _, c in matrix) - 5000) if ports else None

        def once(lang: str, n: int, c: int, extra: list[str], expect: str):
            if tw_limit is not None:
                wait_time_wait(tw_limit)
            http(f"{base}/reset", "POST")
            cmd = CLIENTS[lang] + ["--url", base, "--n", str(n), "--concurrency", str(c)] + extra
            srv0, drops0 = server_cpu_s(), listen_drops()
            res, wall, rss, cpu = run_client(cmd, client_cpus)
            srv_cpu_ms = (server_cpu_s() - srv0) * 1000
            stats = {"listen_drops": listen_drops() - drops0}
            time.sleep(0.2)  # дать серверу досчитать отменённые запросы
            stats |= http(f"{base}/stats")
            return res, wall, rss, cpu, srv_cpu_ms, stats, validate(res, stats, n, c, expect)

        # --- проверки корректности ---
        failed = False
        # Warm-варианты отличаются от холодных только прогревом — проверять их отдельно незачем,
        # если холодный двойник есть (у Kotlin его нет: тогда проверяется сам warm-вариант).
        for lang in [l for l in langs if not l.endswith("-warm") or l.removesuffix("-warm") not in CLIENTS]:
            for name, extra, expect, n, c in [
                ("ok", [], "ok", 1000, 100),
                ("fail-fast", ["--fail-at", "300"], "failed", 1000, 100),
                ("timeout", ["--timeout-ms", "1000"], "timeout", 1000, 10),
            ]:
                res, _, _, _, _, stats, problems = once(lang, n, c, extra, expect)
                mark = "OK " if not problems else "ERR"
                failed |= bool(problems)
                print(f"[{mark}] {lang:14} {name:10} requests={stats['requests']:>5} "
                      f"cancelled={stats['cancelled']:>4} max_inflight={stats['max_inflight']:>4}"
                      + ("" if not problems else "  <- " + "; ".join(problems)))
        if args.check or failed:
            sys.exit(1 if failed else 0)

        # --- замеры ---
        out_dir = ROOT / "results" / f"{dt.date.today()}-{socket.gethostname()}"
        out_dir.mkdir(parents=True, exist_ok=True)
        csv_path = out_dir / f"fanout-{dt.datetime.now():%H%M%S}.csv"
        machine = {
            "date": dt.datetime.now().isoformat(timespec="seconds"),
            "platform": platform.platform(), "cpu": cpu_model(),
            "cores_logical": psutil.cpu_count(), "ram_gb": round(psutil.virtual_memory().total / 2**30, 1),
            "delay": args.delay, "versions": runtime_versions(), "profile": args.profile,
            "server_cpus": args.server_cpus, "client_cpus": args.client_cpus,
            "runner_cpus": args.runner_cpus, "cpu_layout": layout_desc,
            "reps": args.reps, "matrix": args.matrix, "langs": args.langs,
            "ephemeral_ports": ephemeral_ports() or None,
            "somaxconn": Path("/proc/sys/net/core/somaxconn").read_text().strip()
                         if Path("/proc/sys/net/core/somaxconn").exists() else None,
        }
        csv_path.with_suffix(".json").write_text(json.dumps(machine, indent=2), encoding="utf-8")

        rows = []
        for n, c in matrix:
            # Дедлайн с большим запасом: замер не должен упираться в таймаут.
            timeout_ms = max(120_000, int(-(-n // c) * delay_ms * 20))
            for lang in langs:
                for rep in range(args.reps):
                    res, wall, rss, cpu, srv_cpu, stats, problems = once(
                        lang, n, c, ["--timeout-ms", str(timeout_ms)], "ok")
                    if problems:
                        print(f"!! {lang} n={n} c={c}: {'; '.join(problems)}")
                    rows.append({"lang": lang, "n": n, "concurrency": c, "rep": rep,
                                 "elapsed_ms": res["elapsed_ms"], "wall_ms": round(wall, 1),
                                 "cpu_ms": round(cpu, 1),
                                 # CPU основной фазы, если клиент его сообщает (warm-варианты Java)
                                 "phase_cpu_ms": res.get("phase_cpu_ms", ""),
                                 "warmup_n": res.get("warmup_n", 0),
                                 "srv_cpu_ms": round(srv_cpu, 1), "peak_rss_mb": round(rss, 1),
                                 "listen_drops": stats["listen_drops"],
                                 "conns": stats.get("conns", ""),
                                 "valid": not problems})
                print(f"  done {lang} n={n} c={c}", flush=True)

        with csv_path.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=list(rows[0]))
            w.writeheader()
            w.writerows(rows)

        # --- сводка ---
        md_path = report.write_report(csv_path, machine, delay_ms)
        print(f"\nМедианы по {args.reps} прогонам, delay={args.delay}")
        print(report.console(report.summarize(report.load_rows(csv_path), delay_ms)))
        print(f"\nCSV:   {csv_path.relative_to(ROOT)}\nОтчёт: {md_path.relative_to(ROOT)}")
    finally:
        server.terminate()


if __name__ == "__main__":
    main()
