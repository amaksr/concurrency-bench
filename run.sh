#!/usr/bin/env bash
# concurrency-bench: запуск всех тестов на своём железе одной командой.
#
#   curl -fsSL https://raw.githubusercontent.com/amaksr/concurrency-bench/main/run.sh | bash
#   curl -fsSL https://raw.githubusercontent.com/amaksr/concurrency-bench/main/run.sh | bash -s -- --full
#
# или из клона репозитория:  ./run.sh [--full] [-- <флаги раннера>]
#
# Нужен только Docker (Linux, macOS, Windows через WSL2 или Git Bash).
# Ничего не ставит в систему: сборка и замеры идут в контейнере,
# на хосте остаются исходники в ~/concurrency-bench и результаты в results/.
set -euo pipefail

REPO="${BENCH_REPO:-https://github.com/amaksr/concurrency-bench}"
BRANCH="${BENCH_BRANCH:-main}"
WORKDIR="${BENCH_DIR:-$HOME/concurrency-bench}"
IMAGE="concurrency-bench"
PROFILE="quick"
SCENARIO="all"
RUNNER_ARGS=()

usage() {
  cat <<'EOF'
Использование: run.sh [--quick | --full] [--scenario 01|02|03|04|all] [-- флаги раннера]

  --quick     быстрая проверка, ~10 минут (по умолчанию)
  --full      всё, что опубликовано в README, ~70 минут
  --scenario  01 — fan-out, 02 — N ждущих задач, 03 — CPU-bound на 1…N ядрах, 04 — общий кэш,
              all — все (по умолчанию)
  --          дальше — флаги раннера выбранного сценария (только вместе с --scenario 01, 02, 03 или 04):
              --scenario 01 -- --langs go,rust --matrix 10000x1000 --reps 3
              --scenario 02 -- --langs go,java --matrix 1000000 --reps 3
              --scenario 03 -- --langs go,python,python-ft --matrix 1,6 --reps 3
              --scenario 04 -- --parts flight --langs java,java-future --reps 3

Переменные окружения:
  BENCH_DIR   куда положить исходники (по умолчанию ~/concurrency-bench)
  BENCH_TAG   имя папки с результатами (по умолчанию — модель CPU)
EOF
}

while (($#)); do
  case "$1" in
    --quick) PROFILE="quick" ;;
    --full)  PROFILE="full" ;;
    --scenario) shift; SCENARIO="${1:-}" ;;
    -h|--help) usage; exit 0 ;;
    --) shift; RUNNER_ARGS=("$@"); break ;;
    *) echo "Неизвестный аргумент: $1" >&2; usage; exit 2 ;;
  esac
  shift
done
case "$SCENARIO" in 01|02|03|04|all) ;; *) echo "--scenario: 01, 02, 03, 04 или all" >&2; exit 2 ;; esac
if [[ "$SCENARIO" == "all" && ${#RUNNER_ARGS[@]} -gt 0 ]]; then
  echo "Флаги раннера после -- у сценариев разные: укажите --scenario 01, 02, 03 или 04" >&2; exit 2
fi

say()  { printf '\033[1;34m>> %s\033[0m\n' "$*"; }
warn() { printf '\033[1;33m!! %s\033[0m\n' "$*"; }
die()  { printf '\033[1;31mxx %s\033[0m\n' "$*" >&2; exit 1; }

# --- 1. Docker ---
command -v docker >/dev/null || die "Не найден docker. Установите Docker Engine или Docker Desktop."
docker info >/dev/null 2>&1 || die "Docker установлен, но демон недоступен: запустите Docker Desktop / sudo systemctl start docker, или добавьте пользователя в группу docker."

# --- 2. Исходники: текущий клон или свежий архив ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]:-.}")" 2>/dev/null && pwd || echo .)"
if [[ -f "$SCRIPT_DIR/Dockerfile" && -f "$SCRIPT_DIR/runner/fanout.py" ]]; then
  SRC="$SCRIPT_DIR"
  say "Исходники: $SRC"
else
  SRC="$WORKDIR"
  say "Скачиваю $REPO ($BRANCH) в $SRC"
  mkdir -p "$SRC"
  command -v curl >/dev/null || die "Нужен curl"
  curl -fsSL "$REPO/archive/refs/heads/$BRANCH.tar.gz" | tar xz -C "$SRC" --strip-components=1
fi
cd "$SRC"

# Git Bash на Windows: пути для docker -v нужны в формате C:/...
HOST_RESULTS="$SRC/results"
if [[ "$(uname -s)" =~ MINGW|MSYS|CYGWIN ]]; then
  export MSYS_NO_PATHCONV=1
  HOST_RESULTS="$(cygpath -m "$HOST_RESULTS")"
fi
mkdir -p "$SRC/results"

# --- 3. Имя для результатов: модель CPU, без имени хоста ---
cpu_name() {
  if [[ -r /proc/cpuinfo ]]; then grep -m1 'model name' /proc/cpuinfo | cut -d: -f2
  elif command -v sysctl >/dev/null && sysctl -n machdep.cpu.brand_string >/dev/null 2>&1; then sysctl -n machdep.cpu.brand_string
  else echo "${PROCESSOR_IDENTIFIER:-unknown-cpu}"; fi
}
TAG="${BENCH_TAG:-$(cpu_name | tr '[:upper:]' '[:lower:]' | sed -E 's/\(r\)|\(tm\)|cpu|processor|[0-9]+-core//g; s/[^a-z0-9]+/-/g; s/^-+|-+$//g' | cut -c1-40)}"

# --- 4. Предупреждения о шуме ---
if [[ -r /proc/loadavg ]]; then
  LOAD=$(cut -d' ' -f1 /proc/loadavg)
  awk "BEGIN{exit !($LOAD > 1.0)}" && warn "Load average $LOAD: машина не простаивает, разброс замеров будет больше."
fi
RUNNING=$(docker ps -q | wc -l | tr -d ' ')
((RUNNING > 0)) && warn "Запущено других контейнеров: $RUNNING. Для чистых замеров лучше их остановить."
if [[ "$(uname -s)" != "Linux" ]]; then
  warn "Docker работает внутри VM (Docker Desktop): цифры будут ниже и шумнее, чем на нативном Linux."
fi

# --- 5. Сборка и запуск ---
say "Сборка образа (первый раз — несколько минут)…"
docker build -q -t "$IMAGE" . >/dev/null

if [[ "$SCENARIO" == "01" || "$SCENARIO" == "all" ]]; then
  say "Сценарий 01, fan-out: профиль $PROFILE, результаты в results/"
  docker run --rm --hostname "$TAG" \
    --ulimit nofile=1048576:1048576 \
    --sysctl net.core.somaxconn=16384 \
    --sysctl net.ipv4.tcp_max_syn_backlog=16384 \
    --sysctl net.ipv4.ip_local_port_range="1024 65535" \
    -v "$HOST_RESULTS:/bench/results" \
    "$IMAGE" --profile "$PROFILE" --cpus auto ${RUNNER_ARGS[@]+"${RUNNER_ARGS[@]}"}
fi

if [[ "$SCENARIO" == "02" || "$SCENARIO" == "all" ]]; then
  say "Сценарий 02, N ждущих задач: профиль $PROFILE"
  # --pids-limit: у java-platform 100 000 потоков ОС, а systemd по умолчанию ограничивает
  # контейнер ~15% от kernel.threads-max.
  docker run --rm --hostname "$TAG" \
    --pids-limit 200000 \
    -v "$HOST_RESULTS:/bench/results" \
    --entrypoint uv "$IMAGE" run runner/sleepers.py \
    --profile "$PROFILE" --cpus auto ${RUNNER_ARGS[@]+"${RUNNER_ARGS[@]}"} \
    || warn "В сценарии 02 есть невалидные прогоны — см. вывод выше и CSV."
fi

if [[ "$SCENARIO" == "03" || "$SCENARIO" == "all" ]]; then
  say "Сценарий 03, CPU-bound на 1…N ядрах: профиль $PROFILE"
  docker run --rm --hostname "$TAG"     -v "$HOST_RESULTS:/bench/results"     --entrypoint uv "$IMAGE" run runner/cpu.py     --profile "$PROFILE" --cpus auto ${RUNNER_ARGS[@]+"${RUNNER_ARGS[@]}"}     || warn "В сценарии 03 есть невалидные прогоны — см. вывод выше и CSV."
fi

if [[ "$SCENARIO" == "04" || "$SCENARIO" == "all" ]]; then
  say "Сценарий 04, общий кэш: профиль $PROFILE"
  docker run --rm --hostname "$TAG" \
    -v "$HOST_RESULTS:/bench/results" \
    --entrypoint uv "$IMAGE" run runner/cache.py \
    --profile "$PROFILE" --cpus auto ${RUNNER_ARGS[@]+"${RUNNER_ARGS[@]}"} \
    || warn "В сценарии 04 есть невалидные прогоны — см. вывод выше и CSV."
fi

# --- 6. Тепловая карта по свежему CSV ---
LATEST_CSV=""
[[ "$SCENARIO" == "01" || "$SCENARIO" == "all" ]] && LATEST_CSV=$(cd "$SRC" && ls -t results/*/fanout-*.csv 2>/dev/null | head -1 || true)
if [[ -n "$LATEST_CSV" ]]; then
  say "Тепловая карта…"
  docker run --rm --entrypoint uv -v "$HOST_RESULTS:/bench/results" "$IMAGE" \
    run runner/heatmap.py "/bench/$LATEST_CSV" \
    --title "$(cpu_name | sed 's/^ *//') · профиль $PROFILE · $(uname -s)" >/dev/null \
    || warn "Не удалось построить тепловую карту (CSV на месте, можно построить вручную: uv run runner/heatmap.py $LATEST_CSV)"
fi

# --- 7. Графики сценариев 02 и 03 по свежим CSV ---
LATEST2_CSV=""; LATEST3_CSV=""
[[ "$SCENARIO" == "02" || "$SCENARIO" == "all" ]] && LATEST2_CSV=$(cd "$SRC" && ls -t results/*/sleepers-*.csv 2>/dev/null | head -1 || true)
[[ "$SCENARIO" == "03" || "$SCENARIO" == "all" ]] && LATEST3_CSV=$(cd "$SRC" && ls -t results/*/cpu-*.csv 2>/dev/null | head -1 || true)
CHART_ARGS=()
[[ -n "$LATEST2_CSV" ]] && CHART_ARGS+=(--sleepers "/bench/$LATEST2_CSV")
[[ -n "$LATEST3_CSV" ]] && CHART_ARGS+=(--cpu "/bench/$LATEST3_CSV")
if ((${#CHART_ARGS[@]})); then
  say "Графики…"
  docker run --rm --entrypoint uv -v "$HOST_RESULTS:/bench/results" "$IMAGE" \
    run runner/charts.py "${CHART_ARGS[@]}" \
    --title "$(cpu_name | sed 's/^ *//') · профиль $PROFILE · $(uname -s)" >/dev/null \
    || warn "Не удалось построить графики (CSV на месте, можно построить вручную: uv run runner/charts.py ${CHART_ARGS[*]#/bench/})"
fi

# Контейнер пишет от root — вернуть файлы текущему пользователю (на Linux).
if [[ "$(uname -s)" == "Linux" ]]; then
  docker run --rm --entrypoint chown -v "$HOST_RESULTS:/bench/results" "$IMAGE" \
    -R "$(id -u):$(id -g)" /bench/results
fi

LATEST=""
[[ "$SCENARIO" == "01" || "$SCENARIO" == "all" ]] && LATEST=$(ls -t "$SRC"/results/*/fanout-*.md 2>/dev/null | head -1 || true)
LATEST2=""
[[ "$SCENARIO" == "02" || "$SCENARIO" == "all" ]] && LATEST2=$(ls -t "$SRC"/results/*/sleepers-*.md 2>/dev/null | head -1 || true)
LATEST3=""
[[ "$SCENARIO" == "03" || "$SCENARIO" == "all" ]] && LATEST3=$(ls -t "$SRC"/results/*/cpu-*.md 2>/dev/null | head -1 || true)
LATEST4=""
[[ "$SCENARIO" == "04" || "$SCENARIO" == "all" ]] && LATEST4=$(ls -t "$SRC"/results/*/cache-*.md 2>/dev/null | head -1 || true)
HEATMAP="$SRC/${LATEST_CSV%.csv}-heatmap.png"
echo
say "Готово."
if [[ -n "$LATEST" ]]; then echo "   Отчёт fan-out: $LATEST"; fi
if [[ -n "$LATEST_CSV" && -f "$HEATMAP" ]]; then echo "   Тепловая карта: $HEATMAP"; fi
if [[ -n "$LATEST2" ]]; then echo "   Отчёт «N ждущих задач»: $LATEST2"; fi
MEMORY_PNG="$SRC/${LATEST2_CSV%.csv}-memory.png"
if [[ -n "$LATEST2_CSV" && -f "$MEMORY_PNG" ]]; then echo "   График памяти: $MEMORY_PNG"; fi
if [[ -n "$LATEST3" ]]; then echo "   Отчёт «CPU-bound»: $LATEST3"; fi
SPEEDUP_PNG="$SRC/${LATEST3_CSV%.csv}-speedup.png"
if [[ -n "$LATEST3_CSV" && -f "$SPEEDUP_PNG" ]]; then echo "   График ускорения: $SPEEDUP_PNG"; fi
if [[ -n "$LATEST4" ]]; then echo "   Отчёт «Общий кэш»: $LATEST4"; fi
echo "   Поделиться результатами: откройте issue или PR в $REPO с папкой $(dirname "${LATEST_CSV:-results/$(date -u +%F)-$TAG/x}")/"
