package collector

import (
	"math"
	"net"
	"net/url"
	"strings"
	"sync"
	"time"

	"github.com/shirou/gopsutil/v4/mem"
	gopsnet "github.com/shirou/gopsutil/v4/net"
)

type netPrevSample struct {
	at        time.Time
	bytesRecv uint64
	bytesSent uint64
	errors    uint64
}

var (
	netStateMu  sync.Mutex
	netPrev     *netPrevSample
	probeTarget string
)

// SetProbeTarget sets the TCP host:port (derived from server URL) used for RTT/jitter/loss probes.
func SetProbeTarget(serverURL string) {
	raw := strings.TrimSpace(serverURL)
	if raw == "" {
		return
	}
	u, err := url.Parse(raw)
	if err != nil || u.Host == "" {
		return
	}
	host := u.Hostname()
	port := u.Port()
	if port == "" {
		if strings.EqualFold(u.Scheme, "https") {
			port = "443"
		} else {
			port = "80"
		}
	}
	netStateMu.Lock()
	probeTarget = net.JoinHostPort(host, port)
	netStateMu.Unlock()
}

type extendedMetrics struct {
	SwapPercent       float64
	NetInMbps         float64
	NetOutMbps        float64
	NetErrRate        float64
	LatencyMs         float64
	JitterMs          float64
	PacketLossPercent float64
}

func collectExtendedMetrics() extendedMetrics {
	var out extendedMetrics

	if sw, err := mem.SwapMemory(); err == nil {
		out.SwapPercent = sw.UsedPercent
	}

	var target string
	netStateMu.Lock()
	target = probeTarget
	netStateMu.Unlock()

	now := time.Now()
	if counters, err := gopsnet.IOCounters(false); err == nil && len(counters) > 0 {
		c := counters[0]
		totalErr := c.Errin + c.Errout + c.Dropin + c.Dropout

		netStateMu.Lock()
		if netPrev != nil {
			elapsed := now.Sub(netPrev.at).Seconds()
			if elapsed >= 0.5 && c.BytesRecv >= netPrev.bytesRecv && c.BytesSent >= netPrev.bytesSent {
				out.NetInMbps = float64(c.BytesRecv-netPrev.bytesRecv) * 8.0 / elapsed / 1_000_000.0
				out.NetOutMbps = float64(c.BytesSent-netPrev.bytesSent) * 8.0 / elapsed / 1_000_000.0
			}
			if elapsed >= 0.5 && totalErr >= netPrev.errors {
				out.NetErrRate = float64(totalErr-netPrev.errors) / elapsed
			}
		}
		netPrev = &netPrevSample{
			at:        now,
			bytesRecv: c.BytesRecv,
			bytesSent: c.BytesSent,
			errors:    totalErr,
		}
		netStateMu.Unlock()
	}

	if target != "" {
		out.LatencyMs, out.JitterMs, out.PacketLossPercent = probeTCPStats(target, 2)
	}

	return out
}

func probeTCPStats(target string, count int) (latencyMs, jitterMs, lossPct float64) {
	if count <= 0 {
		return 0, 0, 0
	}
	rtts := make([]float64, 0, count)
	failed := 0
	for i := 0; i < count; i++ {
		start := time.Now()
		conn, err := net.DialTimeout("tcp", target, 400*time.Millisecond)
		if err != nil {
			failed++
			continue
		}
		rtt := float64(time.Since(start).Microseconds()) / 1000.0
		_ = conn.Close()
		rtts = append(rtts, rtt)
	}
	lossPct = (float64(failed) / float64(count)) * 100.0
	if len(rtts) == 0 {
		return 0, 0, lossPct
	}
	sum := 0.0
	for _, v := range rtts {
		sum += v
	}
	latencyMs = sum / float64(len(rtts))
	if len(rtts) >= 2 {
		jSum := 0.0
		for i := 1; i < len(rtts); i++ {
			jSum += math.Abs(rtts[i] - rtts[i-1])
		}
		jitterMs = jSum / float64(len(rtts)-1)
	}
	return latencyMs, jitterMs, lossPct
}
