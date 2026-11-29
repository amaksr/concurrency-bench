# syntax=docker/dockerfile:1
# Воспроизводимое окружение для замеров: версии всех рантаймов зафиксированы здесь.
#
#   docker build -t concurrency-bench .
#   docker run --rm --hostname docker-linux -v "$PWD/results:/bench/results" concurrency-bench --reps 5

# ---------- Go 1.25: mock-server + клиент ----------
FROM golang:1.25-bookworm AS go-build
WORKDIR /src
COPY mock-server/ mock-server/
COPY scenarios/01-fanout/go/ scenarios/01-fanout/go/
COPY scenarios/02-sleepers/go/ scenarios/02-sleepers/go/
COPY scenarios/03-cpu/go/ scenarios/03-cpu/go/
COPY scenarios/04-cache/go/ scenarios/04-cache/go/
RUN cd mock-server && CGO_ENABLED=0 go build -o /out/mock-server . \
 && cd /src/scenarios/01-fanout/go && CGO_ENABLED=0 go build -o /out/fanout-go . \
 && cd /src/scenarios/02-sleepers/go && CGO_ENABLED=0 go build -o /out/sleepers-go . \
 && cd /src/scenarios/03-cpu/go && CGO_ENABLED=0 go build -o /out/cpu-go . \
 && cd /src/scenarios/04-cache/go && CGO_ENABLED=0 go build -o /out/cache-go .

# ---------- Rust ----------
FROM rust:1.91-bookworm AS rust-build
WORKDIR /src
COPY scenarios/01-fanout/rust/ .
RUN cargo build --release && mkdir -p /out && cp target/release/fanout-rust /out/
COPY scenarios/02-sleepers/rust/ /src2/
RUN cd /src2 && cargo build --release && cp target/release/sleepers-rust /out/
COPY scenarios/03-cpu/rust/ /src3/
RUN cd /src3 && cargo build --release && cp target/release/cpu-rust /out/
COPY scenarios/04-cache/rust/ /src4/
RUN cd /src4 && cargo build --release && cp target/release/cache-rust /out/
# C++ (сценарий 03) — g++ из того же образа (buildpack-deps); libstdc++ статически,
# чтобы бинарник не зависел от её версии в runtime-образе.
COPY scenarios/03-cpu/cpp/ /src-cpp/
RUN g++ -O2 -std=c++20 -pthread -static-libstdc++ -static-libgcc -o /out/cpu-cpp /src-cpp/main.cpp \
 && g++ --version | head -1 > /out/CPP_VERSION

# ---------- Java 25 (Maven: JDK HttpClient + Apache HttpClient 5) ----------
FROM maven:3.9-eclipse-temurin-25 AS java-build
WORKDIR /src
COPY scenarios/01-fanout/java/pom.xml .
RUN mvn -q -B dependency:go-offline
COPY scenarios/01-fanout/java/src/ src/
RUN mvn -q -B package dependency:copy-dependencies -DoutputDirectory=target/lib \
 && mkdir -p /out/java && cp -r target/classes target/lib /out/java/
# Сценарий 02 — один файл без зависимостей.
COPY scenarios/02-sleepers/java/Main.java /src2/
RUN javac -d /out/java-sleepers /src2/Main.java
COPY scenarios/03-cpu/java/Main.java /src3/
RUN javac -d /out/java-cpu /src3/Main.java
COPY scenarios/04-cache/java/Main.java /src4/
RUN javac -d /out/java-cache /src4/Main.java

# ---------- Kotlin 2.4 на той же JVM (Maven: корутины + Ktor CIO) ----------
FROM maven:3.9-eclipse-temurin-25 AS kotlin-build
WORKDIR /src
COPY scenarios/01-fanout/kotlin/pom.xml .
RUN mvn -q -B dependency:go-offline
COPY scenarios/01-fanout/kotlin/src/ src/
RUN mvn -q -B package dependency:copy-dependencies -DoutputDirectory=target/lib  && mkdir -p /out/kotlin && cp -r target/classes target/lib /out/kotlin/
WORKDIR /src2
COPY scenarios/02-sleepers/kotlin/pom.xml .
RUN mvn -q -B dependency:go-offline
COPY scenarios/02-sleepers/kotlin/src/ src/
RUN mvn -q -B package dependency:copy-dependencies -DoutputDirectory=target/lib \
 && mkdir -p /out/kotlin-sleepers && cp -r target/classes target/lib /out/kotlin-sleepers/
WORKDIR /src3
COPY scenarios/03-cpu/kotlin/pom.xml .
RUN mvn -q -B dependency:go-offline
COPY scenarios/03-cpu/kotlin/src/ src/
RUN mvn -q -B package dependency:copy-dependencies -DoutputDirectory=target/lib \
 && mkdir -p /out/kotlin-cpu && cp -r target/classes target/lib /out/kotlin-cpu/
WORKDIR /src4
COPY scenarios/04-cache/kotlin/pom.xml .
RUN mvn -q -B dependency:go-offline
COPY scenarios/04-cache/kotlin/src/ src/
RUN mvn -q -B package dependency:copy-dependencies -DoutputDirectory=target/lib \
 && mkdir -p /out/kotlin-cache && cp -r target/classes target/lib /out/kotlin-cache/

# ---------- C# / .NET 10: JIT (self-contained) и Native AOT ----------
FROM mcr.microsoft.com/dotnet/sdk:10.0 AS dotnet-build
ARG TARGETARCH
# clang и zlib нужны компилятору Native AOT.
RUN apt-get update && apt-get install -y --no-install-recommends clang zlib1g-dev \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /src
COPY scenarios/01-fanout/csharp/ .
RUN RID=linux-$([ "$TARGETARCH" = "arm64" ] && echo arm64 || echo x64) \
 && dotnet publish -c Release -r "$RID" --self-contained -o /out/csharp \
 && rm -rf obj bin \
 && dotnet publish -c Release -r "$RID" -p:PublishAot=true -o /out/csharp-aot \
 && dotnet --version > /out/csharp/SDK_VERSION
COPY scenarios/02-sleepers/csharp/ /src2/
RUN cd /src2 && RID=linux-$([ "$TARGETARCH" = "arm64" ] && echo arm64 || echo x64) \
 && dotnet publish -c Release -r "$RID" --self-contained -o /out/csharp-sleepers
COPY scenarios/03-cpu/csharp/ /src3/
RUN cd /src3 && RID=linux-$([ "$TARGETARCH" = "arm64" ] && echo arm64 || echo x64) \
 && dotnet publish -c Release -r "$RID" --self-contained -o /out/csharp-cpu
COPY scenarios/04-cache/csharp/ /src4/
RUN cd /src4 && RID=linux-$([ "$TARGETARCH" = "arm64" ] && echo arm64 || echo x64) \
 && dotnet publish -c Release -r "$RID" --self-contained -o /out/csharp-cache

# ---------- Node.js 26 LTS (undici) ----------
FROM node:26-bookworm-slim AS node-build
WORKDIR /src
COPY scenarios/01-fanout/node/package.json scenarios/01-fanout/node/package-lock.json ./
RUN npm ci --omit=dev --no-audit --no-fund
COPY scenarios/01-fanout/node/main.mjs .

# ---------- Elixir 1.20 / OTP 29 (Finch): release вместе с ERTS ----------
FROM elixir:1.20-otp-29 AS elixir-build
ENV MIX_ENV=prod
WORKDIR /src
COPY scenarios/01-fanout/elixir/mix.exs scenarios/01-fanout/elixir/mix.lock ./
RUN mix local.hex --force && mix local.rebar --force && mix deps.get --only prod && mix deps.compile
COPY scenarios/01-fanout/elixir/lib/ lib/
COPY scenarios/01-fanout/elixir/rel/ rel/
RUN mix release --quiet && cp -r _build/prod/rel/fanout /out  && elixir --version | tail -1 > /out/VERSION
# Сценарий 02 — без зависимостей, свой release (свой vm.args: +P для миллиона процессов).
WORKDIR /src2
COPY scenarios/02-sleepers/elixir/ .
RUN mix release --quiet && cp -r _build/prod/rel/sleepers /out-sleepers
WORKDIR /src3
COPY scenarios/03-cpu/elixir/ .
RUN mix release --quiet && cp -r _build/prod/rel/cpu /out-cpu
WORKDIR /src4
COPY scenarios/04-cache/elixir/ .
RUN mix release --quiet && cp -r _build/prod/rel/cache /out-cache

# ---------- runtime: JRE 25 + uv + Python 3.14 ----------
FROM eclipse-temurin:25-jre
COPY --from=ghcr.io/astral-sh/uv:0.11.19 /uv /uvx /usr/local/bin/
ENV BENCH_GO_VERSION=go1.25 \
    BENCH_RUST_VERSION=rustc-1.91 \
    BENCH_KOTLIN_VERSION=kotlin-2.4.21 \
    UV_PYTHON_INSTALL_DIR=/opt/python \
    UV_LINK_MODE=copy \
    UV_PYTHON=3.14
WORKDIR /bench

COPY scenarios/01-fanout/python/ scenarios/01-fanout/python/
RUN cd scenarios/01-fanout/python && uv sync
# Сценарий 03: free-threaded сборка CPython 3.14 (без GIL) — отдельное окружение без зависимостей.
RUN uv venv -q --python 3.14t scenarios/03-cpu/python/.venv-ft

COPY runner/ runner/
# Прогреть окружение раннера (psutil), чтобы docker run не ходил в сеть.
RUN uv run runner/fanout.py --help > /dev/null \
 && uv run runner/sleepers.py --help > /dev/null \
 && uv run runner/cpu.py --help > /dev/null \
 && uv run runner/cache.py --help > /dev/null \
 && uv run runner/heatmap.py --help > /dev/null \
 && uv run runner/charts.py --help > /dev/null

COPY --from=go-build   /out/      bin/
COPY --from=rust-build /out/      bin/
COPY --from=java-build /out/java  bin/java
COPY --from=java-build /out/java-sleepers bin/java-sleepers
COPY --from=java-build /out/java-cpu bin/java-cpu
COPY --from=java-build /out/java-cache bin/java-cache
COPY --from=kotlin-build /out/kotlin bin/kotlin
COPY --from=kotlin-build /out/kotlin-sleepers bin/kotlin-sleepers
COPY --from=kotlin-build /out/kotlin-cpu bin/kotlin-cpu
COPY --from=kotlin-build /out/kotlin-cache bin/kotlin-cache
COPY --from=dotnet-build /out/csharp     bin/csharp
COPY --from=dotnet-build /out/csharp-aot bin/csharp-aot
COPY --from=dotnet-build /out/csharp-sleepers bin/csharp-sleepers
COPY --from=dotnet-build /out/csharp-cpu bin/csharp-cpu
COPY --from=dotnet-build /out/csharp-cache bin/csharp-cache
# Бинарнику node нужны glibc, libstdc++ и libatomic — последней в базовом образе нет.
# libsctp1 — без неё ERTS при старте пишет предупреждение в stderr (модуль socket).
RUN apt-get update && apt-get install -y --no-install-recommends libatomic1 libsctp1 && rm -rf /var/lib/apt/lists/*
COPY --from=node-build /usr/local/bin/node /usr/local/bin/node
COPY --from=node-build /src/ bin/node/
COPY --from=elixir-build /out/ bin/elixir/
COPY --from=elixir-build /out-sleepers/ bin/elixir-sleepers/
COPY --from=elixir-build /out-cpu/ bin/elixir-cpu/
COPY --from=elixir-build /out-cache/ bin/elixir-cache/
COPY scenarios/ scenarios/

ENTRYPOINT ["uv", "run", "runner/fanout.py"]
