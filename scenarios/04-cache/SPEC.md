# Сценарий 04 — общий кэш

Как задачи делят состояние. Первые три сценария меряют единицу конкурентности; здесь — общий
словарь, к которому одновременно обращаются все задачи. Модели расходятся сильнее, чем в сценариях 01–03:
общая память с блокировками (Go, Rust, Java, Kotlin, C#), общая память без параллелизма (Python с GIL,
Node.js) и отсутствие общей памяти (Elixir: кэш — процесс или таблица ETS).

Две части, один клиент: `--part hits` и `--part flight`. Вытеснения (LRU, TTL) нет намеренно: с ним
сценарий становится сравнением библиотек кэширования, а не моделей.

## Хеш-функция

Все решения о ключах и значениях принимаются одной 32-битной функцией (lowbias32), чтобы контрольные суммы
совпадали во всех языках. Все операции — по модулю 2^32:

```
mix(x):  x ^= x >> 16;  x *= 0x7feb352d;  x ^= x >> 15;  x *= 0x846ca68b;  x ^= x >> 16
val(k) = mix(k ^ 0xA5A5A5A5)          — значение ключа k
```

## Часть 1: попадания (`--part hits`)

```
<client> --part hits --ops 20000000 --keys 100000 --write-pct 5
```

1. До замера заполнить словарь: `cache[k] = val(k)` для `k` в `0 … keys−1`. Ключи и значения — 32-битные целые.
2. `W` = число доступных ядер (affinity), как в сценарии 03. Запустить `W` исполнителей — идиоматичная
   единица языка (горутина, поток, процесс BEAM). Исполнитель `w` выполняет операции с номерами
   `[w·ops/W, (w+1)·ops/W)`.
3. Операция `i`:
   ```
   h = mix(i + 1)
   g = mix(h ^ 0x9E3779B9)
   hot = ((h >> 8) % 100) < 80                      — 80% обращений к 1% ключей
   key = hot ? g % (keys / 100) : g % keys
   если (h % 100) < write_pct:  cache[key] = val(key)           — запись
   иначе:                       sum += cache[key] (mod 2^32)    — чтение; ключа нет — ошибка
   ```
   Запись кладёт то же значение, поэтому результат чтения не зависит от порядка операций и числа
   исполнителей: контрольная сумма одна для всех языков.
4. Таймер — от запуска исполнителей до завершения всех.

Вывод:

```json
{"lang":"go","part":"hits","ops":20000000,"keys":100000,"write_pct":5,"workers":6,"reads":19000917,
 "writes":999083,"missing":0,"checksum":123,"status":"ok","compute_ms":812.4,"phase_cpu_ms":4790.1}
```

## Часть 2: защита от «стада» (`--part flight`)

```
<client> --part flight --requests 10000 --keys 100 --load-ms 100
```

Кэш пуст. Одновременно запускаются `requests` задач; задача `j` просит ключ `j % keys`. Промах —
«загрузка»: ожидание `load_ms` (как запрос к базе или к LLM), затем значение `val(key)`. Задача
возвращает значение из кэша или от загрузки.

Правильный кэш грузит каждый ключ **один раз**, сколько бы задач ни попросили его одновременно
(single-flight). Клиент считает загрузки атомарным счётчиком.

Вывод:

```json
{"lang":"go","part":"flight","requests":10000,"keys":100,"load_ms":100,"workers":6,"loads":100,"ok":10000,
 "checksum":123,"status":"ok","compute_ms":104.2,"phase_cpu_ms":61.0}
```

`ok` — сколько задач получили верное значение; `status` = `ok`, если `ok == requests`. `loads` —
метрика, а не условие валидности: наивные варианты нарочно показывают, сколько лишних загрузок даёт
«проверил — не нашёл — загрузил».

## Варианты

| Вариант | hits | flight |
|---|---|---|
| `go` | `map` + `sync.RWMutex` | `singleflight.Group` + `sync.Map`, повторная проверка кэша внутри `Do` |
| `go-syncmap` | `sync.Map` | — |
| `rust` | `RwLock<HashMap>` (std) | `DashMap<_, Arc<tokio::sync::OnceCell>>` |
| `rust-dashmap` | `DashMap` | — |
| `java` | `ConcurrentHashMap`, платформенные потоки | `computeIfAbsent` с загрузкой внутри, virtual threads |
| `java-future` | — | `computeIfAbsent` → `CompletableFuture`, загрузка вне блокировки |
| `kotlin` | — | `ConcurrentHashMap<_, Deferred>`, `async(start = LAZY)` |
| `csharp` | `ConcurrentDictionary` | `GetOrAdd(key, LoadAsync)` |
| `csharp-lazy` | — | `GetOrAdd(key, new Lazy<Task<int>>(…))` |
| `node` | `Map`, один поток | `Map` промисов |
| `python` | `dict`, потоки с GIL | `dict` задач asyncio |
| `python-ft` | `dict`, free-threaded 3.14t | — |
| `python-naive` | — | проверил → `await load` → положил |
| `elixir-ets` | ETS `read_concurrency` + `write_concurrency` | — |
| `elixir-genserver` | `GenServer` с `Map` | — |
| `elixir` | — | `GenServer`: ждущие ключа копятся, загрузка — отдельный процесс |

Kotlin в части hits не участвует — там он ничем не отличается от Java (`ConcurrentHashMap` на той же JVM).
Node.js не может разделить `Map` между worker'ами: hits идут в одном потоке, это и есть результат.
