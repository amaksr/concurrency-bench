// Сценарий 03 на Rust: rayon — пул потоков по числу доступных ядер с work stealing.
// tokio здесь не при чём: его планировщик — для ожидания, а CPU-работу в нём принято
// уносить в spawn_blocking или в rayon.
use rayon::prelude::*;
use std::time::Instant;

fn work(seed: u32, iters: u64) -> u32 {
    let mut x = seed;
    for _ in 0..iters {
        x ^= x << 13;
        x ^= x >> 17;
        x ^= x << 5;
    }
    x
}

#[cfg(unix)]
fn cpu_ms() -> f64 {
    unsafe {
        let mut ru: libc::rusage = std::mem::zeroed();
        libc::getrusage(libc::RUSAGE_SELF, &mut ru);
        let us = |t: libc::timeval| t.tv_sec as f64 * 1e6 + t.tv_usec as f64;
        (us(ru.ru_utime) + us(ru.ru_stime)) / 1000.0
    }
}

#[cfg(not(unix))]
fn cpu_ms() -> f64 {
    0.0
}

fn arg(name: &str, def: u64) -> u64 {
    let args: Vec<String> = std::env::args().collect();
    args.windows(2)
        .find(|w| w[0] == name)
        .map(|w| w[1].parse().expect("число"))
        .unwrap_or(def)
}

fn main() {
    let tasks = arg("--tasks", 1000) as u32;
    let iters = arg("--iters", 2_000_000);

    let cpu0 = cpu_ms();
    let t0 = Instant::now();
    // Глобальный пул rayon создаётся при первом обращении — внутри замера.
    let (ok, sum) = (0..tasks)
        .into_par_iter()
        .map(|i| (1u32, work(i + 1, iters)))
        .reduce(|| (0, 0), |a, b| (a.0 + b.0, a.1 ^ b.1));
    let compute_ms = t0.elapsed().as_secs_f64() * 1000.0;
    let cpu = cpu_ms() - cpu0;

    println!(
        "{{\"lang\":\"rust\",\"tasks\":{tasks},\"iters\":{iters},\"workers\":{},\"ok\":{ok},\"status\":\"ok\",\
         \"checksum\":{sum},\"compute_ms\":{compute_ms:.3},\"phase_cpu_ms\":{cpu:.1}}}",
        rayon::current_num_threads()
    );
}
