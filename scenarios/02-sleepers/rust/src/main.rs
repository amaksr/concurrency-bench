// Сценарий 02 на Rust: N задач tokio ждут общий watch-канал.
//
// Задача tokio — stackless: компилятор превращает async-блок в машину состояний, и задача
// хранит только её (плюс заголовок задачи). Шлагбаум — tokio::sync::watch: send() будит всех.
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;
use std::time::Instant;
use tokio::sync::{watch, Notify};
use tokio::task::JoinSet;

fn rss_kb() -> u64 {
    std::fs::read_to_string("/proc/self/status")
        .ok()
        .and_then(|s| {
            s.lines()
                .find(|l| l.starts_with("VmRSS:"))
                .and_then(|l| l.split_whitespace().nth(1)?.parse().ok())
        })
        .unwrap_or(0)
}

#[cfg(unix)]
fn cpu_ms() -> f64 {
    let mut ru: libc::rusage = unsafe { std::mem::zeroed() };
    unsafe { libc::getrusage(libc::RUSAGE_SELF, &mut ru) };
    let us = |t: libc::timeval| t.tv_sec as f64 * 1e3 + t.tv_usec as f64 / 1e3;
    us(ru.ru_utime) + us(ru.ru_stime)
}

#[cfg(not(unix))]
fn cpu_ms() -> f64 {
    0.0
}

#[tokio::main]
async fn main() {
    let args: Vec<String> = std::env::args().collect();
    let n: usize = args
        .iter()
        .position(|a| a == "--n")
        .and_then(|i| args.get(i + 1)?.parse().ok())
        .unwrap_or(100_000);

    let parked = Arc::new(AtomicUsize::new(0));
    let done = Arc::new(AtomicUsize::new(0));
    let all_parked = Arc::new(Notify::new());
    let (gate, gate_rx) = watch::channel(false);

    let rss_base = rss_kb();
    let cpu0 = cpu_ms();
    let t0 = Instant::now();

    let mut set = JoinSet::new();
    for _ in 0..n {
        let (parked, done, all_parked, mut rx) =
            (parked.clone(), done.clone(), all_parked.clone(), gate_rx.clone());
        set.spawn(async move {
            if parked.fetch_add(1, Ordering::AcqRel) + 1 == n {
                all_parked.notify_one(); // сохранит разрешение, даже если main ещё не ждёт
            }
            let _ = rx.wait_for(|open| *open).await;
            done.fetch_add(1, Ordering::Relaxed);
        });
    }
    all_parked.notified().await;
    let spawn = t0.elapsed();
    let rss_parked = rss_kb();

    let t1 = Instant::now();
    gate.send(true).unwrap();
    while set.join_next().await.is_some() {}
    let release = t1.elapsed();
    let cpu = cpu_ms() - cpu0;

    let ok = done.load(Ordering::Relaxed);
    let status = if ok == n { "ok" } else { "failed" };
    println!(
        "{{\"lang\":\"rust\",\"n\":{n},\"ok\":{ok},\"status\":\"{status}\",\"spawn_ms\":{:.3},\"release_ms\":{:.3},\
         \"rss_base_kb\":{rss_base},\"rss_parked_kb\":{rss_parked},\"phase_cpu_ms\":{cpu:.1}}}",
        spawn.as_secs_f64() * 1e3,
        release.as_secs_f64() * 1e3
    );
    std::process::exit(if ok == n { 0 } else { 1 });
}
