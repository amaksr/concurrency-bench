// Fan-out на Go: errgroup + SetLimit + context с дедлайном.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"flag"
	"fmt"
	"io"
	"net/http"
	"os"
	"sync/atomic"
	"time"

	"golang.org/x/sync/errgroup"
)

type result struct {
	Lang        string  `json:"lang"`
	N           int     `json:"n"`
	Concurrency int     `json:"concurrency"`
	OK          int64   `json:"ok"`
	Status      string  `json:"status"`
	ElapsedMs   float64 `json:"elapsed_ms"`
	Error       string  `json:"error,omitempty"`
}

func fetch(ctx context.Context, client *http.Client, url string, id int) error {
	req, err := http.NewRequestWithContext(ctx, http.MethodGet, url, nil)
	if err != nil {
		return err
	}
	resp, err := client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		io.Copy(io.Discard, resp.Body)
		return fmt.Errorf("item %d: HTTP %d", id, resp.StatusCode)
	}
	var body struct {
		ID int `json:"id"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&body); err != nil {
		return err
	}
	if body.ID != id {
		return fmt.Errorf("item %d: got id %d", id, body.ID)
	}
	return nil
}

func main() {
	base := flag.String("url", "http://127.0.0.1:8080", "")
	n := flag.Int("n", 1000, "")
	concurrency := flag.Int("concurrency", 100, "")
	timeoutMs := flag.Int("timeout-ms", 30000, "")
	failAt := flag.Int("fail-at", -1, "")
	// По умолчанию в net/http число соединений не ограничено, и при всплеске Transport
	// открывает больше соединений, чем concurrency: запрос забирает освободившееся
	// соединение, а начатый для него dial всё равно завершается. На 10K одновременных
	// запросов это 10,6–14,5 тыс. соединений и разброс времени до 38%.
	// -1 (по умолчанию) — ограничить concurrency; 0 — как в net/http, без ограничения.
	maxConns := flag.Int("max-conns", -1, "Transport.MaxConnsPerHost (-1 — = concurrency, 0 — без ограничения)")
	flag.Parse()

	// Один клиент на процесс; пул keep-alive соединений >= concurrency.
	transport := http.DefaultTransport.(*http.Transport).Clone()
	transport.MaxIdleConns = *concurrency
	transport.MaxIdleConnsPerHost = *concurrency
	transport.MaxConnsPerHost = *maxConns
	if *maxConns < 0 {
		transport.MaxConnsPerHost = *concurrency
	}
	client := &http.Client{Transport: transport}

	ctx, cancel := context.WithTimeout(context.Background(), time.Duration(*timeoutMs)*time.Millisecond)
	defer cancel()

	var ok atomic.Int64
	start := time.Now()

	// errgroup: первая ошибка отменяет ctx -> все запросы в полёте прерываются.
	// SetLimit блокирует g.Go, пока не освободится слот: одновременно живут
	// не больше concurrency горутин.
	g, gctx := errgroup.WithContext(ctx)
	g.SetLimit(*concurrency)
	for i := 0; i < *n; i++ {
		if gctx.Err() != nil {
			break // уже упали — новые задачи не запускаем
		}
		path := "item"
		if i == *failAt {
			path = "fail"
		}
		url := fmt.Sprintf("%s/%s/%d", *base, path, i)
		g.Go(func() error {
			if err := fetch(gctx, client, url, i); err != nil {
				return err
			}
			ok.Add(1)
			return nil
		})
	}
	err := g.Wait()

	res := result{
		Lang: "go", N: *n, Concurrency: *concurrency, OK: ok.Load(),
		Status: "ok", ElapsedMs: float64(time.Since(start).Microseconds()) / 1000,
	}
	switch {
	case err == nil:
	case errors.Is(ctx.Err(), context.DeadlineExceeded):
		res.Status, res.Error = "timeout", err.Error()
	default:
		res.Status, res.Error = "failed", err.Error()
	}
	json.NewEncoder(os.Stdout).Encode(res)
	if res.Status != "ok" {
		os.Exit(1)
	}
}
