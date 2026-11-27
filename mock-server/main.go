// mock-server — локальный HTTP-сервер с управляемой задержкой для бенчмарков.
//
// Эндпоинты:
//
//	GET  /item/{id}  — ждёт delay (±jitter), отвечает {"id": <id>}
//	GET  /fail/{id}  — ждёт delay, отвечает 500
//	GET  /stats      — счётчики: requests, completed, cancelled, inflight, max_inflight, conns
//	POST /reset      — обнуляет счётчики
//
// Счётчик max_inflight позволяет проверить, что клиент соблюдает лимит
// параллельности, а cancelled — что клиент действительно отменяет запросы
// при fail-fast (сервер видит закрытие соединения через r.Context()).
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"log"
	"math/rand/v2"
	"net"
	"net/http"
	"strconv"
	"sync/atomic"
	"time"
)

type stats struct {
	requests    atomic.Int64
	completed   atomic.Int64
	cancelled   atomic.Int64
	inflight    atomic.Int64
	maxInflight atomic.Int64
	conns       atomic.Int64 // принятые TCP-соединения: видно, переиспользует ли клиент keep-alive
}

func (s *stats) enter() {
	s.requests.Add(1)
	cur := s.inflight.Add(1)
	for {
		prev := s.maxInflight.Load()
		if cur <= prev || s.maxInflight.CompareAndSwap(prev, cur) {
			return
		}
	}
}

func (s *stats) leave() { s.inflight.Add(-1) }

func (s *stats) reset() {
	s.requests.Store(0)
	s.completed.Store(0)
	s.cancelled.Store(0)
	s.conns.Store(0)
	s.maxInflight.Store(s.inflight.Load())
}

type server struct {
	delay  time.Duration
	jitter time.Duration
	st     stats
}

func (s *server) wait(r *http.Request) bool {
	d := s.delay
	if s.jitter > 0 {
		d += time.Duration(rand.Int64N(int64(2*s.jitter))) - s.jitter
	}
	t := time.NewTimer(d)
	defer t.Stop()
	select {
	case <-t.C:
		return true
	case <-r.Context().Done():
		s.st.cancelled.Add(1)
		return false
	}
}

func (s *server) item(w http.ResponseWriter, r *http.Request) {
	id, err := strconv.Atoi(r.PathValue("id"))
	if err != nil {
		http.Error(w, "bad id", http.StatusBadRequest)
		return
	}
	s.st.enter()
	defer s.st.leave()
	if !s.wait(r) {
		return
	}
	w.Header().Set("Content-Type", "application/json")
	fmt.Fprintf(w, `{"id":%d}`, id)
	s.st.completed.Add(1)
}

func (s *server) fail(w http.ResponseWriter, r *http.Request) {
	s.st.enter()
	defer s.st.leave()
	if !s.wait(r) {
		return
	}
	http.Error(w, "injected failure", http.StatusInternalServerError)
	s.st.completed.Add(1)
}

func (s *server) stats(w http.ResponseWriter, _ *http.Request) {
	w.Header().Set("Content-Type", "application/json")
	json.NewEncoder(w).Encode(map[string]int64{
		"requests":     s.st.requests.Load(),
		"completed":    s.st.completed.Load(),
		"cancelled":    s.st.cancelled.Load(),
		"inflight":     s.st.inflight.Load(),
		"max_inflight": s.st.maxInflight.Load(),
		"conns":        s.st.conns.Load(),
	})
}

func main() {
	addr := flag.String("addr", "127.0.0.1:8080", "адрес для прослушивания")
	delay := flag.Duration("delay", 50*time.Millisecond, "задержка ответа")
	jitter := flag.Duration("jitter", 0, "случайное отклонение задержки (±)")
	flag.Parse()

	s := &server{delay: *delay, jitter: *jitter}
	mux := http.NewServeMux()
	mux.HandleFunc("GET /item/{id}", s.item)
	mux.HandleFunc("GET /fail/{id}", s.fail)
	mux.HandleFunc("GET /stats", s.stats)
	mux.HandleFunc("POST /reset", func(w http.ResponseWriter, _ *http.Request) {
		s.st.reset()
		w.WriteHeader(http.StatusNoContent)
	})

	log.Printf("mock-server on %s, delay=%s jitter=%s", *addr, *delay, *jitter)
	srv := &http.Server{Addr: *addr, Handler: mux, ReadHeaderTimeout: 10 * time.Second,
		ConnState: func(_ net.Conn, st http.ConnState) {
			if st == http.StateNew {
				s.st.conns.Add(1)
			}
		}}
	log.Fatal(srv.ListenAndServe())
}
