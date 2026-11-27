//! Fan-out на Rust: tokio + reqwest + tokio::time::timeout. Два режима:
//!
//!   --mode stream (по умолчанию) — futures::buffer_unordered: все запросы
//!       опрашиваются внутри ОДНОЙ задачи tokio. Конкурентно, но не параллельно:
//!       разбор ответов идёт на одном потоке.
//!   --mode spawn — каждый запрос отдельной задачей (tokio::spawn в JoinSet),
//!       лимит через Semaphore. Работа распределяется по всем worker-потокам.
//!
//! Отмена в async Rust — это drop: при ошибке или таймауте стрим / JoinSet
//! дропается, все задачи в полёте отменяются, reqwest закрывает соединения.

use std::sync::Arc;
use std::time::{Duration, Instant};

use futures::{stream, StreamExt, TryStreamExt};
use serde::Deserialize;
use tokio::sync::Semaphore;
use tokio::task::JoinSet;

#[derive(Deserialize)]
struct Item {
    id: usize,
}

struct Args {
    url: String,
    n: usize,
    concurrency: usize,
    timeout_ms: u64,
    fail_at: i64,
    mode: String,
}

fn parse_args() -> Args {
    let mut a = Args {
        url: "http://127.0.0.1:8080".into(),
        n: 1000,
        concurrency: 100,
        timeout_ms: 30_000,
        fail_at: -1,
        mode: "stream".into(),
    };
    let argv: Vec<String> = std::env::args().skip(1).collect();
    for pair in argv.chunks(2) {
        let (k, v) = (pair[0].as_str(), pair.get(1).map(String::as_str).unwrap_or(""));
        match k {
            "--url" => a.url = v.to_string(),
            "--n" => a.n = v.parse().expect("--n"),
            "--concurrency" => a.concurrency = v.parse().expect("--concurrency"),
            "--timeout-ms" => a.timeout_ms = v.parse().expect("--timeout-ms"),
            "--fail-at" => a.fail_at = v.parse().expect("--fail-at"),
            "--mode" => a.mode = v.to_string(),
            other => panic!("unknown argument {other}"),
        }
    }
    a
}

async fn fetch(client: &reqwest::Client, url: String, id: usize) -> Result<(), String> {
    let resp = client.get(&url).send().await.map_err(|e| e.to_string())?;
    if resp.status() != reqwest::StatusCode::OK {
        return Err(format!("item {id}: HTTP {}", resp.status().as_u16()));
    }
    let item: Item = resp.json().await.map_err(|e| e.to_string())?;
    if item.id != id {
        return Err(format!("item {id}: got id {}", item.id));
    }
    Ok(())
}

#[tokio::main]
async fn main() {
    let args = parse_args();
    // Один клиент на процесс; пул keep-alive соединений >= concurrency.
    let client = reqwest::Client::builder()
        .pool_max_idle_per_host(args.concurrency)
        .build()
        .expect("client");

    let url_for = |i: usize| {
        let path = if i as i64 == args.fail_at { "fail" } else { "item" };
        format!("{}/{}/{}", args.url, path, i)
    };
    let mut ok: u64 = 0;
    let start = Instant::now();
    let deadline = Duration::from_millis(args.timeout_ms);

    let outcome = if args.mode == "spawn" {
        let sem = Arc::new(Semaphore::new(args.concurrency));
        let work = async {
            let mut set = JoinSet::new();
            for i in 0..args.n {
                // Ленивый запуск, как у errgroup.SetLimit: задача создаётся, когда есть слот.
                let permit = sem.clone().acquire_owned().await.expect("semaphore closed");
                let (client, url) = (client.clone(), url_for(i));
                set.spawn(async move {
                    let res = fetch(&client, url, i).await;
                    drop(permit);
                    res
                });
                // Собрать уже завершённые — чтобы заметить ошибку, не дожидаясь конца цикла.
                while let Some(r) = set.try_join_next() {
                    r.map_err(|e| e.to_string())??;
                    ok += 1;
                }
            }
            while let Some(r) = set.join_next().await {
                r.map_err(|e| e.to_string())??;
                ok += 1;
            }
            Ok::<(), String>(())
            // При раннем return (ошибка) set дропается — все задачи отменяются.
        };
        tokio::time::timeout(deadline, work).await
    } else {
        let work = stream::iter(0..args.n)
            .map(|i| fetch(&client, url_for(i), i))
            // Не больше concurrency futures одновременно — без отдельного семафора.
            .buffer_unordered(args.concurrency)
            .try_for_each(|()| {
                ok += 1;
                futures::future::ready(Ok(()))
            });
        tokio::time::timeout(deadline, work).await
    };

    let (status, error) = match outcome {
        Ok(Ok(())) => ("ok", None),
        Ok(Err(e)) => ("failed", Some(e)),
        Err(_) => ("timeout", Some("deadline exceeded".to_string())),
    };
    let elapsed_ms = start.elapsed().as_secs_f64() * 1000.0;

    let mut out = serde_json::json!({
        "lang": if args.mode == "spawn" { "rust-spawn" } else { "rust" },
        "n": args.n,
        "concurrency": args.concurrency,
        "ok": ok,
        "status": status,
        "elapsed_ms": (elapsed_ms * 1000.0).round() / 1000.0,
    });
    if let Some(e) = error {
        out["error"] = e.into();
    }
    println!("{out}");
    std::process::exit(if status == "ok" { 0 } else { 1 });
}
