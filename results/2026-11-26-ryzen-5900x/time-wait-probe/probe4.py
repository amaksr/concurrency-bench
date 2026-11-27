# Раунд 4: первый прогон 100K x 10K быстрый, остальные медленные. Виноват TIME_WAIT?
import json, os, subprocess, sys, tempfile, time, urllib.request

B = "/bench/bin"
SRV, CLI = set(range(0, 6)), set(range(6, 12))
os.sched_setaffinity(0, {12})
PORT = 18090
BASE = f"http://127.0.0.1:{PORT}"
srv = subprocess.Popen([f"{B}/mock-server", "-addr", f"127.0.0.1:{PORT}", "-delay", "50ms"],
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                       preexec_fn=lambda: os.sched_setaffinity(0, SRV))
for _ in range(50):
    try:
        urllib.request.urlopen(f"{BASE}/stats"); break
    except OSError:
        time.sleep(0.1)

def http(path, method="GET"):
    with urllib.request.urlopen(urllib.request.Request(BASE + path, method=method)) as r:
        b = r.read()
        return json.loads(b) if b else {}

def tcp_states():
    tw = est = 0
    for f in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            for l in open(f).readlines()[1:]:
                s = l.split()[3]
                tw += s == "06"; est += s == "01"
        except OSError:
            pass
    return tw, est

CLIENTS = {
    "go": [f"{B}/fanout-go"],
    "go-unlimited": [f"{B}/fanout-go", "--max-conns", "0"],
    "rust-spawn": [f"{B}/fanout-rust", "--mode", "spawn"],
    "csharp-aot": [f"{B}/csharp-aot/fanout-csharp"],
}

def run(lang, n=100_000, c=10_000):
    tw, _ = tcp_states()
    http("/reset", "POST")
    with tempfile.TemporaryFile() as out:
        p = subprocess.Popen(CLIENTS[lang] + ["--url", BASE, "--n", str(n), "--concurrency", str(c),
                                              "--timeout-ms", "300000"],
                             stdout=out, stderr=subprocess.DEVNULL,
                             preexec_fn=lambda: os.sched_setaffinity(0, CLI))
        _, status, ru = os.wait4(p.pid, 0)
        out.seek(0)
        res = json.loads(out.read().decode().strip().splitlines()[-1])
    time.sleep(0.2)
    stv = http("/stats")
    print(f"  {lang:13} tw_before={tw:>6} el={res['elapsed_ms']:7.0f} user={ru.ru_utime:5.2f}s "
          f"sys={ru.ru_stime:5.2f}s conns={stv['conns']:>6} ok={res['status'] == 'ok'}", flush=True)

def wait_clean():
    t0 = time.time()
    while tcp_states()[0] > 100 and time.time() - t0 < 90:
        time.sleep(1)
    print(f"  (ждали {time.time() - t0:.0f} с, TIME_WAIT={tcp_states()[0]})", flush=True)

try:
    print("port range:", open("/proc/sys/net/ipv4/ip_local_port_range").read().split(),
          "tw_reuse:", open("/proc/sys/net/ipv4/tcp_tw_reuse").read().strip())
    print("== подряд")
    for _ in range(5):
        run("go")
    print("== с ожиданием TIME_WAIT")
    for _ in range(3):
        wait_clean(); run("go")
    if len(sys.argv) > 1:
        for lang in ("go-unlimited", "rust-spawn", "csharp-aot"):
            print(f"== {lang}: подряд, затем после ожидания")
            wait_clean()
            for _ in range(3):
                run(lang)
finally:
    srv.terminate()
