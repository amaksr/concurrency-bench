// Сценарий 02 на Go: N горутин ждут закрытия общего канала.
//
// Горутина — стек от 2 КБ (растёт копированием), планировщик M:N, вытеснение по сигналам.
// Шлагбаум — close(gate): закрытый канал будит всех ждущих разом.
package main

import (
	"flag"
	"fmt"
	"os"
	"strconv"
	"strings"
	"sync"
	"sync/atomic"
	"time"
)

// rssKB — VmRSS из /proc/self/status (Linux); на других ОС 0.
func rssKB() int64 {
	data, err := os.ReadFile("/proc/self/status")
	if err != nil {
		return 0
	}
	for _, line := range strings.Split(string(data), "\n") {
		if strings.HasPrefix(line, "VmRSS:") {
			v, _ := strconv.ParseInt(strings.Fields(line)[1], 10, 64)
			return v
		}
	}
	return 0
}

func ms(d time.Duration) float64 { return float64(d.Microseconds()) / 1000 }

func main() {
	nFlag := flag.Int("n", 100000, "")
	flag.Parse()
	n := int64(*nFlag)

	var parked, done atomic.Int64
	gate := make(chan struct{})
	allParked := make(chan struct{})
	var wg sync.WaitGroup

	rssBase := rssKB()
	cpu0 := cpuMs()
	t0 := time.Now()

	wg.Add(int(n))
	for i := int64(0); i < n; i++ {
		go func() {
			defer wg.Done()
			if parked.Add(1) == n {
				close(allParked)
			}
			<-gate
			done.Add(1)
		}()
	}
	<-allParked
	spawn := time.Since(t0)
	rssParked := rssKB()

	t1 := time.Now()
	close(gate)
	wg.Wait()
	release := time.Since(t1)
	cpu := cpuMs() - cpu0

	status := "ok"
	if done.Load() != n {
		status = "failed"
	}
	fmt.Printf(`{"lang":"go","n":%d,"ok":%d,"status":"%s","spawn_ms":%.3f,"release_ms":%.3f,`+
		`"rss_base_kb":%d,"rss_parked_kb":%d,"phase_cpu_ms":%.1f}`+"\n",
		n, done.Load(), status, ms(spawn), ms(release), rssBase, rssParked, cpu)
	if status != "ok" {
		os.Exit(1)
	}
}
