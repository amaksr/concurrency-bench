#!/usr/bin/env bash
# Сборка mock-server и клиентов всех сценариев в ./bin
set -euo pipefail
cd "$(dirname "$0")"
EXE=""; [[ "${OS:-}" == "Windows_NT" ]] && EXE=".exe"
mkdir -p bin

echo "== mock-server";  (cd mock-server && go build -o "../bin/mock-server$EXE" .)
echo "== go";           (cd scenarios/01-fanout/go && go build -o "../../../bin/fanout-go$EXE" .)
echo "== java";         (cd scenarios/01-fanout/java && ${MVN:-mvn} -q -B package dependency:copy-dependencies -DoutputDirectory=target/lib \
                          && rm -rf ../../../bin/java && mkdir -p ../../../bin/java && cp -r target/classes target/lib ../../../bin/java/)
echo "== kotlin";       (cd scenarios/01-fanout/kotlin && ${MVN:-mvn} -q -B package dependency:copy-dependencies -DoutputDirectory=target/lib                           && rm -rf ../../../bin/kotlin && mkdir -p ../../../bin/kotlin && cp -r target/classes target/lib ../../../bin/kotlin/)
echo "== python";       (cd scenarios/01-fanout/python && uv sync -q)
echo "== rust";         (cd scenarios/01-fanout/rust && cargo build --release -q && cp "target/release/fanout-rust$EXE" ../../../bin/)
echo "== csharp";       (cd scenarios/01-fanout/csharp && dotnet publish -c Release -o ../../../bin/csharp -v q --nologo && rm -rf obj bin)
# Native AOT требует нативный тулчейн (clang на Linux/macOS, MSVC на Windows) — без него вариант пропускаем.
echo "== csharp-aot";   (cd scenarios/01-fanout/csharp && dotnet publish -c Release -p:PublishAot=true -o ../../../bin/csharp-aot -v q --nologo \
                          && rm -rf obj bin) || echo "   csharp-aot пропущен: нет тулчейна Native AOT"
echo "== node";         (cd scenarios/01-fanout/node && npm ci --omit=dev --no-audit --no-fund --silent)
echo "== elixir";       (cd scenarios/01-fanout/elixir && export MIX_ENV=prod && mix deps.get -q --only prod && mix release --overwrite --quiet                           && rm -rf ../../../bin/elixir && cp -r _build/prod/rel/fanout ../../../bin/elixir                           && elixir --version | tail -1 > ../../../bin/elixir/VERSION)
# --- сценарий 02-sleepers (Node.js и Python запускаются из исходников) ---
S2=scenarios/02-sleepers
echo "== 02 go";     (cd $S2/go && go build -o "../../../bin/sleepers-go$EXE" .)
echo "== 02 rust";   (cd $S2/rust && cargo build --release -q && cp "target/release/sleepers-rust$EXE" ../../../bin/)
echo "== 02 java";   (rm -rf bin/java-sleepers && javac -d bin/java-sleepers $S2/java/Main.java)
echo "== 02 kotlin"; (cd $S2/kotlin && ${MVN:-mvn} -q -B package dependency:copy-dependencies -DoutputDirectory=target/lib && rm -rf ../../../bin/kotlin-sleepers && mkdir -p ../../../bin/kotlin-sleepers && cp -r target/classes target/lib ../../../bin/kotlin-sleepers/)
echo "== 02 csharp"; (cd $S2/csharp && dotnet publish -c Release -o ../../../bin/csharp-sleepers -v q --nologo && rm -rf obj bin)
echo "== 02 elixir"; (cd $S2/elixir && MIX_ENV=prod mix release --overwrite --quiet && rm -rf ../../../bin/elixir-sleepers && cp -r _build/prod/rel/sleepers ../../../bin/elixir-sleepers)
# --- сценарий 03-cpu (Node.js и Python запускаются из исходников) ---
S3=scenarios/03-cpu
echo "== 03 go";     (cd $S3/go && go build -o "../../../bin/cpu-go$EXE" .)
echo "== 03 rust";   (cd $S3/rust && cargo build --release -q && cp "target/release/cpu-rust$EXE" ../../../bin/)
echo "== 03 cpp";    (command -v g++ >/dev/null && g++ -O2 -std=c++20 -pthread -o "bin/cpu-cpp$EXE" $S3/cpp/main.cpp \
                      && g++ --version | head -1 > bin/CPP_VERSION) || echo "   cpp пропущен: нет g++ (или не Linux)"
echo "== 03 java";   (rm -rf bin/java-cpu && javac -d bin/java-cpu $S3/java/Main.java)
echo "== 03 kotlin"; (cd $S3/kotlin && ${MVN:-mvn} -q -B package dependency:copy-dependencies -DoutputDirectory=target/lib && rm -rf ../../../bin/kotlin-cpu && mkdir -p ../../../bin/kotlin-cpu && cp -r target/classes target/lib ../../../bin/kotlin-cpu/)
echo "== 03 csharp"; (cd $S3/csharp && dotnet publish -c Release -o ../../../bin/csharp-cpu -v q --nologo && rm -rf obj bin)
echo "== 03 elixir"; (cd $S3/elixir && MIX_ENV=prod mix release --overwrite --quiet && rm -rf ../../../bin/elixir-cpu && cp -r _build/prod/rel/cpu ../../../bin/elixir-cpu)
# --- сценарий 04-cache (Node.js и Python запускаются из исходников; python-ft — окружение сценария 03) ---
S4=scenarios/04-cache
echo "== 04 go";     (cd $S4/go && go build -o "../../../bin/cache-go$EXE" .)
echo "== 04 rust";   (cd $S4/rust && cargo build --release -q && cp "target/release/cache-rust$EXE" ../../../bin/)
echo "== 04 java";   (rm -rf bin/java-cache && javac -d bin/java-cache $S4/java/Main.java)
echo "== 04 kotlin"; (cd $S4/kotlin && ${MVN:-mvn} -q -B package dependency:copy-dependencies -DoutputDirectory=target/lib && rm -rf ../../../bin/kotlin-cache && mkdir -p ../../../bin/kotlin-cache && cp -r target/classes target/lib ../../../bin/kotlin-cache/)
echo "== 04 csharp"; (cd $S4/csharp && dotnet publish -c Release -o ../../../bin/csharp-cache -v q --nologo && rm -rf obj bin)
echo "== 04 elixir"; (cd $S4/elixir && MIX_ENV=prod mix release --overwrite --quiet && rm -rf ../../../bin/elixir-cache && cp -r _build/prod/rel/cache ../../../bin/elixir-cache)
# Free-threaded CPython (python-ft): uv скачает сборку 3.14t, если её нет.
echo "== 03 python-ft"; (uv venv -q --allow-existing --python 3.14t $S3/python/.venv-ft) || echo "   python-ft пропущен"
echo "done"
