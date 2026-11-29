# AMD Ryzen 9 5900X · 2026-11-26

Полные результаты, по которым построены таблицы и выводы в [README](../../README.md).

**Стенд:** AMD Ryzen 9 5900X (12 ядер / 24 потока), 15 ГБ, Fedora 43, ядро 7.2, Docker 29.9, governor `performance`.
Один Docker-образ ([Dockerfile](../../Dockerfile)), запуск через [scripts/run-isolated.sh](../../scripts/run-isolated.sh):
mock-сервер на CPU 0–5, клиент на CPU 6–11, раннер на CPU 12, SMT-соседи не используются,
посторонние контейнеры на время замеров остановлены. Медианы по 5 повторам.

Версии: Go 1.25, Rust 1.91, g++ 12.2, Temurin 25.0.5, Kotlin 2.4.21, .NET SDK 10.0.404, Node.js 26.13.1,
Elixir 1.20.5 / OTP 29, Python 3.14.5 (и free-threaded 3.14.5t).

| Файл | Что внутри |
|---|---|
| `fanout.csv` | Сценарий 01: все прогоны, 420 строк. Колонка `run` — из какого прогона строка (см. ниже) |
| `fanout.md` | Таблицы сценария 01 — те же, что в README |
| `fanout-heatmap.png` | Тепловая карта сценария 01 |
| `fanout.json` | Описание машины и параметры каждого из четырёх прогонов |
| `sleepers.csv` / `.md` / `.json` | Сценарий 02: N ждущих задач, 160 прогонов |
| `sleepers-memory.png` | Сценарий 02: память на ждущую задачу |
| `cpu.csv` / `.md` / `.json` | Сценарий 03: CPU-bound на 1…N ядрах, 560 прогонов. Дата в `cpu.json` — 27-е: в контейнере время UTC |
| `cache.csv` / `.md` / `.json` | Сценарий 04: общий кэш, 495 прогонов. Снят 27-го (в `cache.json` — 28-е: в контейнере время UTC) |
| `cpu-speedup.png` | Сценарий 03: ускорение на 6 ядрах, крупные и мелкие задачи |
| `host-info.txt` | `lscpu`, governor, память, версия Docker |
| `vt-control/` | Сценарий 02, контрольный прогон 27-го к медленному пробуждению virtual threads: Java VT и корутины Kotlin на общем `CompletableFuture`, VT с 1/2/6/12 carrier-потоками; N = 1 000 000, 40 прогонов |
| `time-wait-probe/` | Скрипт и вывод проверки эфемерных портов и TIME_WAIT (см. «Оговорки» в README) |

**Сценарий 01 снят за четыре прогона** на одном образе и одной методике: `134721` — полный профиль
(14 вариантов), `173413` — Node.js, `194104` — Kotlin, `223522` — Elixir. В каждом из трёх дополнительных был
контрольный вариант (Go или `java-warm`), он совпал с полным профилем в пределах 4%; в `fanout.csv` у контрольных
вариантов оставлены строки полного профиля.

**Контрольный прогон `vt-control/`** повторить:
`RUNNER=sleepers STOP_CONTAINERS=1 ./scripts/run-isolated.sh --langs java,java-future,java-p1,java-p2,java-p6,java-p12,kotlin,kotlin-future --matrix 1000000 --reps 5`.
Вариант `java` в нём совпал с основным прогоном в пределах 1% (6,84 против 6,89 с на пробуждение).

Пересобрать таблицы и картинку из этих файлов:

```bash
python runner/report.py results/2026-11-26-ryzen-5900x/fanout.csv
uv run runner/heatmap.py results/2026-11-26-ryzen-5900x/fanout.csv -o results/2026-11-26-ryzen-5900x/fanout-heatmap.png \
    --title "Fan-out · AMD Ryzen 9 5900X · медианы по 5 повторам"
uv run runner/sleepers.py --report results/2026-11-26-ryzen-5900x/sleepers.csv
uv run runner/cpu.py --report results/2026-11-26-ryzen-5900x/cpu.csv
uv run runner/cache.py --report results/2026-11-26-ryzen-5900x/cache.csv
uv run runner/sleepers.py --report results/2026-11-26-ryzen-5900x/vt-control/sleepers.csv
uv run runner/charts.py --sleepers results/2026-11-26-ryzen-5900x/sleepers.csv --cpu results/2026-11-26-ryzen-5900x/cpu.csv \
    --title "AMD Ryzen 9 5900X · медианы по 5 повторам"
```
