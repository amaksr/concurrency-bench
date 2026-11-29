// Сценарий 04 на Go: общий кэш.
//
//	--part hits    GOMAXPROCS горутин над общим map[uint32]uint32 под sync.RWMutex
//	               (--impl syncmap — sync.Map, рассчитанный на «читают часто, пишут редко»).
//	--part flight  по горутине на запрос; singleflight.Group объединяет одновременные загрузки ключа,
//	               готовые значения лежат в sync.Map. Внутри Do кэш проверяется ещё раз: запрос, который
//	               промахнулся до записи в кэш, но пришёл в Do после завершения загрузки, иначе грузил бы снова.
package main

import (
	"encoding/json"
	"flag"
	"fmt"
	"os"
	"runtime"
	"strconv"
	"sync"
	"sync/atomic"
	"time"

	"golang.org/x/sync/singleflight"
)

func mix(x uint32) uint32 {
	x ^= x >> 16
	x *= 0x7feb352d
	x ^= x >> 15
	x *= 0x846ca68b
	x ^= x >> 16
	return x
}

func val(k uint32) uint32 { return mix(k ^ 0xA5A5A5A5) }

// store — общий интерфейс двух реализаций кэша для части hits.
type store interface {
	get(k uint32) (uint32, bool)
	put(k, v uint32)
}

type rwMap struct {
	mu sync.RWMutex
	m  map[uint32]uint32
}

func (s *rwMap) get(k uint32) (uint32, bool) {
	s.mu.RLock()
	v, ok := s.m[k]
	s.mu.RUnlock()
	return v, ok
}

func (s *rwMap) put(k, v uint32) {
	s.mu.Lock()
	s.m[k] = v
	s.mu.Unlock()
}

type syncMap struct{ m sync.Map }

func (s *syncMap) get(k uint32) (uint32, bool) {
	v, ok := s.m.Load(k)
	if !ok {
		return 0, false
	}
	return v.(uint32), true
}

func (s *syncMap) put(k, v uint32) { s.m.Store(k, v) }

type part struct{ sum, reads, writes, missing uint64 }

func runRange(c store, lo, hi uint64, keys, writePct uint32) part {
	var p part
	var sum uint32
	hotN := keys / 100
	for i := lo; i < hi; i++ {
		h := mix(uint32(i + 1))
		g := mix(h ^ 0x9E3779B9)
		var key uint32
		if (h>>8)%100 < 80 {
			key = g % hotN
		} else {
			key = g % keys
		}
		if h%100 < writePct {
			c.put(key, val(key))
			p.writes++
		} else if v, ok := c.get(key); ok {
			sum += v
			p.reads++
		} else {
			p.missing++
		}
	}
	p.sum = uint64(sum)
	return p
}

func hits(impl string, ops uint64, keys, writePct uint32) map[string]any {
	var c store
	lang := "go"
	if impl == "syncmap" {
		c, lang = &syncMap{}, "go-syncmap"
	} else {
		c = &rwMap{m: make(map[uint32]uint32, keys)}
	}
	for k := uint32(0); k < keys; k++ {
		c.put(k, val(k))
	}
	workers := runtime.GOMAXPROCS(0)
	parts := make([]part, workers)

	cpu0 := cpuMs()
	t0 := time.Now()
	var wg sync.WaitGroup
	for w := 0; w < workers; w++ {
		wg.Add(1)
		go func(w int) {
			defer wg.Done()
			parts[w] = runRange(c, uint64(w)*ops/uint64(workers), uint64(w+1)*ops/uint64(workers), keys, writePct)
		}(w)
	}
	wg.Wait()
	computeMs := float64(time.Since(t0).Microseconds()) / 1000
	cpu := cpuMs() - cpu0

	var total part
	var sum uint32
	for _, p := range parts {
		sum += uint32(p.sum)
		total.reads += p.reads
		total.writes += p.writes
		total.missing += p.missing
	}
	status := "ok"
	if total.missing > 0 {
		status = "failed"
	}
	return map[string]any{"lang": lang, "part": "hits", "ops": ops, "keys": keys, "write_pct": writePct,
		"workers": workers, "reads": total.reads, "writes": total.writes, "missing": total.missing,
		"checksum": sum, "status": status, "compute_ms": computeMs, "phase_cpu_ms": cpu}
}

func flight(requests int, keys uint32, loadMs int) map[string]any {
	var cache sync.Map
	var group singleflight.Group
	var loads atomic.Int64
	get := func(k uint32) uint32 {
		if v, ok := cache.Load(k); ok {
			return v.(uint32)
		}
		v, _, _ := group.Do(strconv.FormatUint(uint64(k), 10), func() (any, error) {
			if v, ok := cache.Load(k); ok {
				return v, nil
			}
			loads.Add(1)
			time.Sleep(time.Duration(loadMs) * time.Millisecond)
			v := val(k)
			cache.Store(k, v)
			return v, nil
		})
		return v.(uint32)
	}

	results := make([]uint32, requests)
	cpu0 := cpuMs()
	t0 := time.Now()
	var wg sync.WaitGroup
	for j := 0; j < requests; j++ {
		wg.Add(1)
		go func(j int) {
			defer wg.Done()
			results[j] = get(uint32(j) % keys)
		}(j)
	}
	wg.Wait()
	computeMs := float64(time.Since(t0).Microseconds()) / 1000
	cpu := cpuMs() - cpu0

	ok := 0
	var sum uint32
	for j, v := range results {
		if v == val(uint32(j)%keys) {
			ok++
		}
		sum += v
	}
	status := "ok"
	if ok != requests {
		status = "failed"
	}
	return map[string]any{"lang": "go", "part": "flight", "requests": requests, "keys": keys, "load_ms": loadMs,
		"workers": runtime.GOMAXPROCS(0), "loads": loads.Load(), "ok": ok, "checksum": sum, "status": status,
		"compute_ms": computeMs, "phase_cpu_ms": cpu}
}

func main() {
	partName := flag.String("part", "hits", "hits | flight")
	impl := flag.String("impl", "rwmutex", "для hits: rwmutex | syncmap")
	ops := flag.Uint64("ops", 20_000_000, "операций (hits)")
	keys := flag.Uint("keys", 100_000, "ключей")
	writePct := flag.Uint("write-pct", 5, "процент записей (hits)")
	requests := flag.Int("requests", 10_000, "запросов (flight)")
	loadMs := flag.Int("load-ms", 100, "время загрузки, мс (flight)")
	flag.Parse()

	var out map[string]any
	if *partName == "flight" {
		out = flight(*requests, uint32(*keys), *loadMs)
	} else {
		out = hits(*impl, *ops, uint32(*keys), uint32(*writePct))
	}
	b, _ := json.Marshal(out)
	fmt.Println(string(b))
	if out["status"] != "ok" {
		os.Exit(1)
	}
}
