package heartbeat

import (
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"io"
	"os"
	"strings"
	"sync/atomic"
	"time"

	"github.com/portalsifast/rs-agent/internal/api"
	"github.com/portalsifast/rs-agent/internal/collector"
	"github.com/portalsifast/rs-agent/internal/commands"
	"github.com/portalsifast/rs-agent/internal/config"
	"github.com/rs/zerolog"
)

const (
	DefaultInterval   = 10 * time.Second
	DefaultMaxBackoff = 15 * time.Minute
)

// API is the subset of the HTTP client used by the heartbeat loop.
type API interface {
	Register(enrollmentKey string, snap collector.Snapshot) (apiKey string, requestID string, err error)
	Heartbeat(apiKey string, snap collector.Snapshot) (api.HeartbeatResult, error)
	ReportCommand(apiKey string, commandID uint64, status string, result map[string]any) error
}

type CommandRunner interface {
	Run(cmd commands.Command) (status string, result map[string]any)
}

type Loop struct {
	cfg     *config.Config
	client  API
	log     zerolog.Logger
	version string

	// Cached self SHA-256 for zero-IO auto-update checks on every heartbeat.
	selfSHA256      string
	lastTriedSHA256 string

	// Short burst polling (1s) when live screen viewing is active.
	burstUntil   time.Time
	lastSnap     *collector.Snapshot
	streamActive atomic.Bool

	// Overridable for tests.
	Collect    func(deviceUUID, agentVersion string) (collector.Snapshot, error)
	Commands   CommandRunner
	Interval   time.Duration
	MaxBackoff time.Duration
}

func New(cfg *config.Config, client API, log zerolog.Logger, version string) *Loop {
	interval := time.Duration(cfg.Interval) * time.Second
	if interval <= 0 {
		interval = DefaultInterval
	}
	if version == "" {
		version = "0.0.0"
	}
	selfHash := ""
	if exePath, err := os.Executable(); err == nil {
		// Clean up leftover .old binary from a previous self-update.
		_ = os.Remove(exePath + ".old")
		selfHash, _ = fileSHA256(exePath)
	}
	return &Loop{
		cfg:        cfg,
		client:     client,
		log:        log,
		version:    version,
		selfSHA256: selfHash,
		Collect:    collector.Collect,
		Commands:   commands.NewRunner(),
		Interval:   interval,
		MaxBackoff: DefaultMaxBackoff,
	}
}

func fileSHA256(path string) (string, error) {
	f, err := os.Open(path)
	if err != nil {
		return "", err
	}
	defer f.Close()
	h := sha256.New()
	if _, err := io.Copy(h, f); err != nil {
		return "", err
	}
	return hex.EncodeToString(h.Sum(nil)), nil
}

func NextBackoff(current, base, max time.Duration) time.Duration {
	if current <= 0 {
		current = base
	}
	next := current * 2
	if next > max {
		return max
	}
	if next < base {
		return base
	}
	return next
}

func (l *Loop) Run(stop <-chan struct{}) {
	wait := l.Interval
	timer := time.NewTimer(0)
	defer timer.Stop()

	for {
		select {
		case <-stop:
			return
		case <-timer.C:
			ok := l.tick()
			if ok {
				if time.Now().Before(l.burstUntil) {
					wait = time.Second
				} else {
					wait = l.Interval
				}
			} else {
				wait = NextBackoff(wait, l.Interval, l.MaxBackoff)
			}
			timer.Reset(wait)
		}
	}
}

func (l *Loop) tick() bool {
	defer func() {
		if r := recover(); r != nil {
			l.log.Error().Interface("panic", r).Str("event", "error").Msg("heartbeat panic recovered")
		}
	}()

	var snap collector.Snapshot
	if l.lastSnap != nil && time.Now().Before(l.burstUntil) {
		// Skip heavy WMI inventory/sensor scans during 1s burst screen polling.
		snap = *l.lastSnap
	} else {
		var err error
		snap, err = l.Collect(l.cfg.UUID, l.version)
		if err != nil {
			l.log.Error().Err(err).Str("event", "error").Msg("collect failed")
			return false
		}
		cached := snap
		l.lastSnap = &cached
	}

	if l.cfg.APIKey == "" {
		l.log.Info().Str("event", "register").Msg("registering device")
		apiKey, requestID, err := l.client.Register(l.cfg.EnrollmentKey, snap)
		if err != nil {
			l.log.Error().Err(err).Str("event", "retry").Str("request_id", requestID).Msg("register failed")
			return false
		}
		if err := l.cfg.SaveAPIKey(apiKey); err != nil {
			l.log.Error().Err(err).Str("event", "error").Msg("persist api key failed")
			return false
		}
		if err := l.cfg.ClearEnrollmentKey(); err != nil {
			l.log.Error().Err(err).Str("event", "error").Msg("clear enrollment key failed")
			return false
		}
		l.log.Info().Str("event", "register").Str("request_id", requestID).Msg("registered")
	}

	hb, err := l.client.Heartbeat(l.cfg.APIKey, snap)
	if err != nil {
		l.log.Error().Err(err).Str("event", "retry").Str("request_id", hb.RequestID).Msg("heartbeat failed")
		return false
	}

	l.runPendingCommands(hb.Commands)
	l.maybeSelfUpdate(hb.Update)

	l.log.Debug().
		Str("event", "heartbeat").
		Str("request_id", hb.RequestID).
		Int("commands", len(hb.Commands)).
		Float64("cpu", snap.Metrics.CPUPercent).
		Float64("ram", snap.Metrics.RAMPercent).
		Float64("disk", snap.Metrics.DiskPercent).
		Msg("heartbeat ok")
	return true
}

func (l *Loop) runPendingCommands(pending []api.PendingCommand) {
	if l.Commands == nil || len(pending) == 0 {
		return
	}

	for _, item := range pending {
		payload := map[string]any{}
		if len(item.Payload) > 0 && string(item.Payload) != "null" && string(item.Payload) != "[]" {
			_ = json.Unmarshal(item.Payload, &payload)
		}
		cmd := commands.Command{
			ID:      item.ID,
			Type:    item.Type,
			Payload: payload,
		}
		if item.Type == commands.TypeStreamScreen {
			l.startScreenStream()
			_ = l.client.ReportCommand(l.cfg.APIKey, item.ID, commands.StatusSucceeded, map[string]any{"streaming": true})
			l.log.Info().Uint64("command_id", item.ID).Str("event", "screen").Msg("mjpeg stream started")
			continue
		}
		if item.Type == commands.TypeCaptureDesktop {
			l.burstUntil = time.Now().Add(20 * time.Second)
		}
		status, result := l.Commands.Run(cmd)
		if err := l.client.ReportCommand(l.cfg.APIKey, item.ID, status, result); err != nil {
			l.log.Error().
				Err(err).
				Uint64("command_id", item.ID).
				Str("type", item.Type).
				Str("event", "error").
				Msg("report command failed")
			continue
		}
		l.log.Info().
			Uint64("command_id", item.ID).
			Str("type", item.Type).
			Str("status", status).
			Str("event", "command").
			Msg("command finished")
	}
}

type screenFrameUploader interface {
	UploadScreenFrame(apiKey string, jpegBytes []byte) (stop bool, err error)
}

func (l *Loop) startScreenStream() {
	uploader, ok := l.client.(screenFrameUploader)
	if !ok || !l.streamActive.CompareAndSwap(false, true) {
		return
	}
	go func() {
		defer l.streamActive.Store(false)
		deadline := time.Now().Add(5 * time.Minute)
		failStreak := 0
		err := commands.StreamDesktop(func(jpegBytes []byte) (bool, error) {
			if time.Now().After(deadline) {
				return true, nil
			}
			stop, err := uploader.UploadScreenFrame(l.cfg.APIKey, jpegBytes)
			if err != nil {
				failStreak++
				if failStreak >= 3 {
					return true, err
				}
				return false, nil
			}
			failStreak = 0
			return stop, nil
		})
		if err != nil {
			l.log.Warn().Err(err).Str("event", "screen").Msg("screen stream ended with error")
		} else {
			l.log.Info().Str("event", "screen").Msg("screen stream stopped")
		}
	}()
}

type binaryDownloader interface {
	DownloadBinary(apiKey, downloadURL, destPath string) error
}

func (l *Loop) maybeSelfUpdate(update *api.UpdateInfo) {
	if update == nil || update.SHA256 == "" || update.DownloadURL == "" || l.selfSHA256 == "" {
		return
	}
	targetHash := strings.ToLower(strings.TrimSpace(update.SHA256))
	if targetHash == strings.ToLower(l.selfSHA256) || targetHash == l.lastTriedSHA256 {
		return
	}
	dl, ok := l.client.(binaryDownloader)
	if !ok {
		return
	}
	exePath, err := os.Executable()
	if err != nil {
		return
	}
	l.lastTriedSHA256 = targetHash
	tmpPath := exePath + ".new"
	oldPath := exePath + ".old"
	_ = os.Remove(tmpPath)

	l.log.Info().Str("event", "update").Str("sha256", targetHash).Msg("downloading new agent binary")
	if err := dl.DownloadBinary(l.cfg.APIKey, update.DownloadURL, tmpPath); err != nil {
		l.log.Error().Err(err).Str("event", "update").Msg("download update failed")
		_ = os.Remove(tmpPath)
		return
	}
	actualHash, err := fileSHA256(tmpPath)
	if err != nil || !strings.EqualFold(actualHash, targetHash) {
		l.log.Error().Str("event", "update").Str("actual", actualHash).Msg("update SHA-256 mismatch; aborting")
		_ = os.Remove(tmpPath)
		return
	}
	_ = os.Remove(oldPath)
	if err := os.Rename(exePath, oldPath); err != nil {
		l.log.Error().Err(err).Str("event", "update").Msg("rename old binary failed")
		_ = os.Remove(tmpPath)
		return
	}
	if err := os.Rename(tmpPath, exePath); err != nil {
		_ = os.Rename(oldPath, exePath)
		l.log.Error().Err(err).Str("event", "update").Msg("swap new binary failed")
		return
	}
	l.log.Info().Str("event", "update").Msg("update applied; restarting service")
	os.Exit(1)
}
