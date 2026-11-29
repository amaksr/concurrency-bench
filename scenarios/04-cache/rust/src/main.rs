// Сценарий 04 на Rust: общий кэш.
//
//   --part hits    по std::thread на ядро (thread::scope) над общим RwLock<HashMap> — хешер по умолчанию
//                  (SipHash, устойчив к HashDoS); --impl dashmap — DashMap: шардированная таблица,
//                  у каждого шарда свой RwLock.
//   --part flight  tokio (многопоточный рантайм, потоков по числу ядер), задача на запрос.
//                  В DashMap лежит Arc<OnceCell>: первая задача ключа грузит, остальные ждут ту же ячейку.
use dashmap::DashMap;
use std::collections::HashMap;
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::{Arc, RwLock};
use std::time::{Duration, Instant};
use tokio::sync::OnceCell;

fn mix(mut x: u32) -> u32 {
    x ^= x >> 16;
    x = x.wrapping_mul(0x7feb352d);
    x ^= x >> 15;
    x = x.wrapping_mul(0x846ca68b);
    x ^= x >> 16;
    x
}

fn val(k: u32) -> u32 {
    mix(k ^ 0xA5A5A5A5)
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

fn arg(name: &str, def: &str) -> String {
    let args: Vec<String> = std::env::args().collect();
    args.windows(2).find(|w| w[0] == name).map(|w| w[1].clone()).unwrap_or(def.to_string())
}

fn num(name: &str, def: u64) -> u64 {
    arg(name, &def.to_string()).parse().expect("число")
}

trait Store: Sync {
    fn get(&self, k: u32) -> Option<u32>;
    fn put(&self, k: u32, v: u32);
}

impl Store for RwLock<HashMap<u32, u32>> {
    fn get(&self, k: u32) -> Option<u32> {
        self.read().unwrap().get(&k).copied()
    }
    fn put(&self, k: u32, v: u32) {
        self.write().unwrap().insert(k, v);
    }
}

impl Store for DashMap<u32, u32> {
    fn get(&self, k: u32) -> Option<u32> {
        DashMap::get(self, &k).map(|v| *v)
    }
    fn put(&self, k: u32, v: u32) {
        self.insert(k, v);
    }
}

#[derive(Default)]
struct Part {
    sum: u32,
    reads: u64,
    writes: u64,
    missing: u64,
}

fn run_range(c: &dyn Store, lo: u64, hi: u64, keys: u32, write_pct: u32) -> Part {
    let mut p = Part::default();
    let hot_n = keys / 100;
    for i in lo..hi {
        let h = mix((i + 1) as u32);
        let g = mix(h ^ 0x9E3779B9);
        let key = if (h >> 8) % 100 < 80 { g % hot_n } else { g % keys };
        if h % 100 < write_pct {
            c.put(key, val(key));
            p.writes += 1;
        } else if let Some(v) = c.get(key) {
            p.sum = p.sum.wrapping_add(v);
            p.reads += 1;
        } else {
            p.missing += 1;
        }
    }
    p
}

fn hits() -> String {
    let ops = num("--ops", 20_000_000);
    let keys = num("--keys", 100_000) as u32;
    let write_pct = num("--write-pct", 5) as u32;
    let dash = arg("--impl", "rwlock") == "dashmap";
    let c: Box<dyn Store> = if dash {
        Box::new(DashMap::<u32, u32>::with_capacity(keys as usize))
    } else {
        Box::new(RwLock::new(HashMap::<u32, u32>::with_capacity(keys as usize)))
    };
    for k in 0..keys {
        c.put(k, val(k));
    }
    let workers = std::thread::available_parallelism().map(|n| n.get()).unwrap_or(1) as u64;

    let cpu0 = cpu_ms();
    let t0 = Instant::now();
    let parts: Vec<Part> = std::thread::scope(|s| {
        let c = &*c;
        let handles: Vec<_> = (0..workers)
            .map(|w| s.spawn(move || run_range(c, w * ops / workers, (w + 1) * ops / workers, keys, write_pct)))
            .collect();
        handles.into_iter().map(|h| h.join().unwrap()).collect()
    });
    let compute_ms = t0.elapsed().as_secs_f64() * 1000.0;
    let cpu = cpu_ms() - cpu0;

    let sum = parts.iter().fold(0u32, |a, p| a.wrapping_add(p.sum));
    let (reads, writes, missing) = parts.iter().fold((0, 0, 0), |a, p| (a.0 + p.reads, a.1 + p.writes, a.2 + p.missing));
    format!(
        "{{\"lang\":\"{}\",\"part\":\"hits\",\"ops\":{ops},\"keys\":{keys},\"write_pct\":{write_pct},\
         \"workers\":{workers},\"reads\":{reads},\"writes\":{writes},\"missing\":{missing},\"checksum\":{sum},\
         \"status\":\"{}\",\"compute_ms\":{compute_ms:.3},\"phase_cpu_ms\":{cpu:.1}}}",
        if dash { "rust-dashmap" } else { "rust" },
        if missing == 0 { "ok" } else { "failed" }
    )
}

fn flight() -> String {
    let requests = num("--requests", 10_000) as u32;
    let keys = num("--keys", 100) as u32;
    let load_ms = num("--load-ms", 100);
    let rt = tokio::runtime::Builder::new_multi_thread().enable_time().build().unwrap();
    let workers = rt.metrics().num_workers();

    let cache: Arc<DashMap<u32, Arc<OnceCell<u32>>>> = Arc::new(DashMap::new());
    let loads = Arc::new(AtomicU64::new(0));
    let cpu0 = cpu_ms();
    let t0 = Instant::now();
    let results: Vec<u32> = rt.block_on(async {
        let handles: Vec<_> = (0..requests)
            .map(|j| {
                let cache = cache.clone();
                let loads = loads.clone();
                tokio::spawn(async move {
                    let k = j % keys;
                    // Ячейку берём под блокировкой шарда и сразу отпускаем её: ждать загрузку под
                    // блокировкой DashMap нельзя — она синхронная и остановила бы поток рантайма.
                    let cell = cache.entry(k).or_default().clone();
                    *cell
                        .get_or_init(|| async {
                            loads.fetch_add(1, Ordering::Relaxed);
                            tokio::time::sleep(Duration::from_millis(load_ms)).await;
                            val(k)
                        })
                        .await
                })
            })
            .collect();
        let mut out = Vec::with_capacity(handles.len());
        for h in handles {
            out.push(h.await.unwrap());
        }
        out
    });
    let compute_ms = t0.elapsed().as_secs_f64() * 1000.0;
    let cpu = cpu_ms() - cpu0;

    let ok = results.iter().enumerate().filter(|(j, v)| **v == val(*j as u32 % keys)).count();
    let sum = results.iter().fold(0u32, |a, v| a.wrapping_add(*v));
    format!(
        "{{\"lang\":\"rust\",\"part\":\"flight\",\"requests\":{requests},\"keys\":{keys},\"load_ms\":{load_ms},\
         \"workers\":{workers},\"loads\":{},\"ok\":{ok},\"checksum\":{sum},\"status\":\"{}\",\
         \"compute_ms\":{compute_ms:.3},\"phase_cpu_ms\":{cpu:.1}}}",
        loads.load(Ordering::Relaxed),
        if ok == requests as usize { "ok" } else { "failed" }
    )
}

fn main() {
    let out = if arg("--part", "hits") == "flight" { flight() } else { hits() };
    println!("{out}");
    if !out.contains("\"status\":\"ok\"") {
        std::process::exit(1);
    }
}
