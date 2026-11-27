// Сценарий 03 на C++20: базовая линия без рантайма — W потоков std::thread, каждый берёт
// номер следующей задачи из атомарного счётчика. W — число ядер из sched_getaffinity:
// std::thread::hardware_concurrency() в glibc возвращает все ядра машины и привязку не видит.
//
//   g++ -O2 -std=c++20 -pthread -o cpu-cpp main.cpp
#include <sched.h>
#include <sys/resource.h>

#include <atomic>
#include <chrono>
#include <cstdint>
#include <cstdio>
#include <cstring>
#include <cstdlib>
#include <thread>
#include <vector>

static uint32_t work(uint32_t seed, long iters) {
    uint32_t x = seed;
    for (long i = 0; i < iters; i++) {
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
    }
    return x;
}

static double cpu_ms() {
    rusage ru{};
    getrusage(RUSAGE_SELF, &ru);
    auto us = [](timeval t) { return t.tv_sec * 1e6 + t.tv_usec; };
    return (us(ru.ru_utime) + us(ru.ru_stime)) / 1000.0;
}

static long arg(int argc, char** argv, const char* name, long def) {
    for (int i = 1; i + 1 < argc; i++)
        if (std::strcmp(argv[i], name) == 0) return std::atol(argv[i + 1]);
    return def;
}

int main(int argc, char** argv) {
    long tasks = arg(argc, argv, "--tasks", 1000);
    long iters = arg(argc, argv, "--iters", 2000000);

    cpu_set_t set;
    sched_getaffinity(0, sizeof(set), &set);
    int workers = CPU_COUNT(&set);

    double cpu0 = cpu_ms();
    auto t0 = std::chrono::steady_clock::now();
    std::atomic<long> next{0}, ok{0};
    std::atomic<uint32_t> sum{0};
    std::vector<std::thread> pool;
    for (int w = 0; w < workers; w++) {
        pool.emplace_back([&] {
            uint32_t acc = 0;
            long done = 0;
            for (long i; (i = next.fetch_add(1)) < tasks; done++) acc ^= work(uint32_t(i) + 1, iters);
            sum.fetch_xor(acc);
            ok.fetch_add(done);
        });
    }
    for (auto& t : pool) t.join();
    double compute_ms = std::chrono::duration<double, std::milli>(std::chrono::steady_clock::now() - t0).count();
    double cpu = cpu_ms() - cpu0;

    std::printf("{\"lang\":\"cpp\",\"tasks\":%ld,\"iters\":%ld,\"workers\":%d,\"ok\":%ld,\"status\":\"ok\","
                "\"checksum\":%u,\"compute_ms\":%.3f,\"phase_cpu_ms\":%.1f}\n",
                tasks, iters, workers, ok.load(), sum.load(), compute_ms, cpu);
}
