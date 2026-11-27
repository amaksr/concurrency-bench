// Сценарий 03 на Go: по горутине на задачу, ожидание — sync.WaitGroup.
// Горутины раскладывает по ядрам планировщик; GOMAXPROCS по умолчанию — число доступных ядер
// (Go учитывает и affinity, и лимит CPU cgroup).
package main

import (
	"flag"
	"fmt"
	"runtime"
	"sync"
	"time"
)

func work(seed uint32, iters int) uint32 {
	x := seed
	for i := 0; i < iters; i++ {
		x ^= x << 13
		x ^= x >> 17
		x ^= x << 5
	}
	return x
}

func main() {
	tasks := flag.Int("tasks", 1000, "число задач")
	iters := flag.Int("iters", 2_000_000, "итераций на задачу")
	flag.Parse()

	cpu0 := cpuMs()
	t0 := time.Now()
	results := make([]uint32, *tasks)
	var wg sync.WaitGroup
	for i := 0; i < *tasks; i++ {
		wg.Add(1)
		go func(i int) {
			defer wg.Done()
			results[i] = work(uint32(i)+1, *iters)
		}(i)
	}
	wg.Wait()
	computeMs := float64(time.Since(t0).Microseconds()) / 1000
	cpu := cpuMs() - cpu0

	var sum uint32
	for _, r := range results {
		sum ^= r
	}
	fmt.Printf(`{"lang":"go","tasks":%d,"iters":%d,"workers":%d,"ok":%d,"status":"ok","checksum":%d,`+
		`"compute_ms":%.3f,"phase_cpu_ms":%.1f}`+"\n",
		*tasks, *iters, runtime.GOMAXPROCS(0), len(results), sum, computeMs, cpu)
}
