#!/usr/bin/env bash
# Замеры на выделенной Linux-машине с изоляцией по ядрам.
#
#   STOP_CONTAINERS=1 ./scripts/run-isolated.sh --reps 5
#   RUNNER=sleepers STOP_CONTAINERS=1 ./scripts/run-isolated.sh --profile full   # сценарий 02
#   RUNNER=cpu STOP_CONTAINERS=1 ./scripts/run-isolated.sh --profile full        # сценарий 03
#   RUNNER=cache STOP_CONTAINERS=1 ./scripts/run-isolated.sh --profile full      # сценарий 04
#
# STOP_CONTAINERS=1 — на время замеров остановить все запущенные контейнеры
# и гарантированно запустить их обратно (trap на EXIT/INT/TERM/HUP).
# SERVER_CPUS / CLIENT_CPUS / RUNNER_CPUS — раскладка по ядрам. По умолчанию
# под Ryzen 5900X: кристалл 0 (CPU 0-5) — mock-server, кристалл 1 (CPU 6-11) —
# клиент, SMT-соседи 13-23 не используются, раннер — на SMT-соседе ядра 0.
set -euo pipefail
cd "$(dirname "$0")/.."

SERVER_CPUS=${SERVER_CPUS:-0-5}
CLIENT_CPUS=${CLIENT_CPUS:-6-11}
RUNNER_CPUS=${RUNNER_CPUS:-12}
HOST_TAG=${HOST_TAG:-$(hostname)}
OUT="results/$(date +%F)-$HOST_TAG"
mkdir -p "$OUT"

# --- снимок хоста ---
{
  echo "== date";    date -Is
  echo "== kernel";  uname -a
  echo "== cpu";     lscpu
  echo "== governor"; cat /sys/devices/system/cpu/cpu*/cpufreq/scaling_governor 2>/dev/null | sort | uniq -c
  echo "== boost";   cat /sys/devices/system/cpu/cpufreq/boost 2>/dev/null || echo n/a
  echo "== mem";     free -m
  echo "== docker";  docker version --format '{{.Server.Version}}'
  # Только число: имена и образы чужих контейнеров в публикуемые результаты не попадают.
  echo "== containers before"; echo "$(docker ps -q | wc -l) running"
} > "$OUT/host-info.txt"

STOPPED=()
restore() {
  if ((${#STOPPED[@]})); then
    echo ">> запускаю обратно: ${STOPPED[*]}"
    docker start "${STOPPED[@]}" >/dev/null || echo "!! не удалось запустить часть контейнеров"
    STOPPED=()
  fi
}
trap restore EXIT
trap 'exit 130' INT TERM HUP

docker build -q -t concurrency-bench . >/dev/null

if [[ "${STOP_CONTAINERS:-0}" == "1" ]]; then
  mapfile -t STOPPED < <(docker ps --format '{{.Names}}')
  if ((${#STOPPED[@]})); then
    echo ">> останавливаю: ${STOPPED[*]}"
    docker stop "${STOPPED[@]}" >/dev/null
  fi
fi

{ echo "== load before run"; cat /proc/loadavg; } >> "$OUT/host-info.txt"

docker run --rm --hostname "$HOST_TAG" \
  --ulimit nofile=1048576:1048576 \
  --pids-limit "${PIDS_LIMIT:-200000}" \
  --sysctl net.core.somaxconn="${SOMAXCONN:-16384}" \
  --sysctl net.ipv4.tcp_max_syn_backlog="${SOMAXCONN:-16384}" \
  --sysctl net.ipv4.ip_local_port_range="1024 65535" \
  -v "$PWD/results:/bench/results" \
  --entrypoint uv concurrency-bench run "runner/${RUNNER:-fanout}.py" \
  --server-cpus "$SERVER_CPUS" --client-cpus "$CLIENT_CPUS" --runner-cpus "$RUNNER_CPUS" \
  "$@"

# Контейнер пишет от root — вернуть файлы текущему пользователю.
docker run --rm --entrypoint chown -v "$PWD/results:/bench/results" concurrency-bench \
  -R "$(id -u):$(id -g)" /bench/results
