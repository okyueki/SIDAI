package api

import (
	"encoding/json"
	"fmt"
	"strings"
	"time"

	"github.com/go-resty/resty/v2"
	"github.com/portalsifast/rs-agent/internal/collector"
	"github.com/rs/zerolog"
)

type Client struct {
	http   *resty.Client
	server string
	log    zerolog.Logger
}

type registerResponse struct {
	Success bool `json:"success"`
	Data    struct {
		DeviceID  uint64 `json:"device_id"`
		UUID      string `json:"uuid"`
		APIKey    string `json:"api_key"`
		RequestID string `json:"request_id"`
	} `json:"data"`
	Error *struct {
		Code      string `json:"code"`
		Message   string `json:"message"`
		RequestID string `json:"request_id"`
	} `json:"error"`
}

type PendingCommand struct {
	ID      uint64          `json:"id"`
	Type    string          `json:"type"`
	Payload json.RawMessage `json:"payload"`
}

type UpdateInfo struct {
	SHA256      string `json:"sha256"`
	DownloadURL string `json:"download_url"`
}

type HeartbeatResult struct {
	RequestID string
	Commands  []PendingCommand
	Update    *UpdateInfo
}

type heartbeatResponse struct {
	Success bool `json:"success"`
	Data    struct {
		Status          string           `json:"status"`
		LastSeenAt      string           `json:"last_seen_at"`
		RequestID       string           `json:"request_id"`
		PendingCommands []PendingCommand `json:"pending_commands"`
		Update          *UpdateInfo      `json:"update"`
	} `json:"data"`
	Error *struct {
		Code      string `json:"code"`
		Message   string `json:"message"`
		RequestID string `json:"request_id"`
	} `json:"error"`
}

type commandResultResponse struct {
	Success bool `json:"success"`
	Data    struct {
		CommandID uint64 `json:"command_id"`
		Status    string `json:"status"`
		RequestID string `json:"request_id"`
	} `json:"data"`
	Error *struct {
		Code      string `json:"code"`
		Message   string `json:"message"`
		RequestID string `json:"request_id"`
	} `json:"error"`
}

func NewClient(server string, log zerolog.Logger) *Client {
	http := resty.New().
		SetTimeout(10 * time.Second).
		SetRetryCount(2).
		SetRetryWaitTime(500 * time.Millisecond).
		SetRetryMaxWaitTime(2 * time.Second)

	cleanServer := strings.TrimRight(server, "/")
	collector.SetProbeTarget(cleanServer)
	return &Client{
		http:   http,
		server: cleanServer,
		log:    log,
	}
}

func (c *Client) Register(enrollmentKey string, snap collector.Snapshot) (apiKey string, requestID string, err error) {
	payload := map[string]any{
		"enrollment_key": enrollmentKey,
		"uuid":           snap.UUID,
		"hostname":       snap.Hostname,
		"computer_name":  snap.ComputerName,
		"ip_address":     snap.IPAddress,
		"mac_address":    snap.MACAddress,
		"agent_version":  snap.AgentVersion,
		"hardware": map[string]any{
			"os":            snap.Hardware.OS,
			"os_version":    snap.Hardware.OSVersion,
			"architecture":  snap.Hardware.Architecture,
			"cpu_model":     snap.Hardware.CPUModel,
			"cpu_cores":     snap.Hardware.CPUCores,
			"ram_total_mb":  snap.Hardware.RAMTotalMB,
			"disk_total_gb": snap.Hardware.DiskTotalGB,
			"manufacturer":  snap.Hardware.Manufacturer,
			"model":         snap.Hardware.Model,
			"serial_number": snap.Hardware.SerialNumber,
			"motherboard":   snap.Hardware.Motherboard,
			"bios":          snap.Hardware.BIOS,
			"boot_time":     snap.Hardware.BootTime.Format(time.RFC3339),
			"timezone":      snap.Hardware.Timezone,
			"domain":        snap.Hardware.Domain,
			"username":      snap.Hardware.Username,
		},
		"critical_software":    criticalSoftwarePayload(snap),
		"usb":                  usbPayload(snap),
		"sensors":              sensorsPayload(snap),
		"suspicious_processes": suspiciousProcessesPayload(snap),
	}

	var body registerResponse
	resp, err := c.http.R().
		SetHeader("Content-Type", "application/json").
		SetBody(payload).
		SetResult(&body).
		Post(c.server + "/api/agent/register")
	if err != nil {
		return "", "", err
	}

	if resp.IsError() || !body.Success {
		msg := "register failed"
		rid := ""
		if body.Error != nil {
			msg = body.Error.Message
			rid = body.Error.RequestID
		}
		return "", rid, fmt.Errorf("%s (status %d)", msg, resp.StatusCode())
	}

	return body.Data.APIKey, body.Data.RequestID, nil
}

func (c *Client) Heartbeat(apiKey string, snap collector.Snapshot) (HeartbeatResult, error) {
	payload := map[string]any{
		"cpu_percent":         snap.Metrics.CPUPercent,
		"ram_percent":         snap.Metrics.RAMPercent,
		"disk_percent":        snap.Metrics.DiskPercent,
		"swap_percent":        snap.Metrics.SwapPercent,
		"net_in_mbps":         snap.Metrics.NetInMbps,
		"net_out_mbps":        snap.Metrics.NetOutMbps,
		"net_err_rate":        snap.Metrics.NetErrRate,
		"latency_ms":          snap.Metrics.LatencyMs,
		"jitter_ms":           snap.Metrics.JitterMs,
		"packet_loss_percent": snap.Metrics.PacketLossPercent,
		"uptime_seconds":      snap.Metrics.UptimeSeconds,
		"hostname":            snap.Hostname,
		"computer_name":       snap.ComputerName,
		"ip_address":          snap.IPAddress,
		"mac_address":         snap.MACAddress,
		"agent_version":       snap.AgentVersion,
		"hardware": map[string]any{
			"manufacturer":  snap.Hardware.Manufacturer,
			"model":         snap.Hardware.Model,
			"serial_number": snap.Hardware.SerialNumber,
			"motherboard":   snap.Hardware.Motherboard,
			"bios":          snap.Hardware.BIOS,
			"domain":        snap.Hardware.Domain,
			"username":      snap.Hardware.Username,
		},
		"critical_software":    criticalSoftwarePayload(snap),
		"usb":                  usbPayload(snap),
		"sensors":              sensorsPayload(snap),
		"suspicious_processes": suspiciousProcessesPayload(snap),
	}

	var body heartbeatResponse
	resp, err := c.http.R().
		SetHeader("Content-Type", "application/json").
		SetHeader("Authorization", "Bearer "+apiKey).
		SetBody(payload).
		SetResult(&body).
		Post(c.server + "/api/agent/heartbeat")
	if err != nil {
		return HeartbeatResult{}, err
	}

	if resp.IsError() || !body.Success {
		msg := "heartbeat failed"
		rid := ""
		if body.Error != nil {
			msg = body.Error.Message
			rid = body.Error.RequestID
		}
		return HeartbeatResult{RequestID: rid}, fmt.Errorf("%s (status %d)", msg, resp.StatusCode())
	}

	return HeartbeatResult{
		RequestID: body.Data.RequestID,
		Commands:  body.Data.PendingCommands,
		Update:    body.Data.Update,
	}, nil
}

func (c *Client) DownloadBinary(apiKey, downloadURL, destPath string) error {
	targetURL := downloadURL
	if !strings.HasPrefix(strings.ToLower(targetURL), "http://") && !strings.HasPrefix(strings.ToLower(targetURL), "https://") {
		targetURL = c.server + "/" + strings.TrimLeft(downloadURL, "/")
	}
	resp, err := c.http.R().
		SetHeader("Authorization", "Bearer "+apiKey).
		SetOutput(destPath).
		Get(targetURL)
	if err != nil {
		return err
	}
	if resp.IsError() {
		return fmt.Errorf("download binary failed (status %d)", resp.StatusCode())
	}
	return nil
}

func (c *Client) UploadScreenFrame(apiKey string, jpegBytes []byte) (stop bool, err error) {
	var body struct {
		Success bool `json:"success"`
		Data    struct {
			Stop bool `json:"stop"`
		} `json:"data"`
	}
	resp, err := c.http.R().
		SetHeader("Authorization", "Bearer "+apiKey).
		SetHeader("Content-Type", "image/jpeg").
		SetBody(jpegBytes).
		SetResult(&body).
		Post(c.server + "/api/agent/screen/frame")
	if err != nil {
		return true, err
	}
	if resp.IsError() || !body.Success {
		return true, fmt.Errorf("upload frame failed (status %d)", resp.StatusCode())
	}
	return body.Data.Stop, nil
}

func (c *Client) ReportCommand(apiKey string, commandID uint64, status string, result map[string]any) error {
	if result == nil {
		result = map[string]any{}
	}

	var body commandResultResponse
	resp, err := c.http.R().
		SetHeader("Content-Type", "application/json").
		SetHeader("Authorization", "Bearer "+apiKey).
		SetBody(map[string]any{
			"command_id": commandID,
			"status":     status,
			"result":     result,
		}).
		SetResult(&body).
		Post(c.server + "/api/agent/commands/result")
	if err != nil {
		return err
	}

	if resp.IsError() || !body.Success {
		msg := "command result failed"
		if body.Error != nil && body.Error.Message != "" {
			msg = body.Error.Message
		}
		return fmt.Errorf("%s (status %d)", msg, resp.StatusCode())
	}

	return nil
}

func criticalSoftwarePayload(snap collector.Snapshot) []map[string]any {
	out := make([]map[string]any, 0, len(snap.CriticalSoftware))
	for _, s := range snap.CriticalSoftware {
		out = append(out, map[string]any{
			"id":     s.ID,
			"name":   s.Name,
			"status": s.Status,
			"detail": s.Detail,
		})
	}
	return out
}

func sensorsPayload(snap collector.Snapshot) map[string]any {
	readings := make([]map[string]any, 0, len(snap.Sensors.Readings))
	for _, r := range snap.Sensors.Readings {
		item := map[string]any{
			"name": r.Name,
		}
		if r.Kind != "" {
			item["kind"] = r.Kind
		}
		if r.Kind == "fan" {
			item["rpm"] = r.RPM
		} else {
			item["temperature_c"] = r.TemperatureC
		}
		readings = append(readings, item)
	}
	out := map[string]any{
		"supported": snap.Sensors.Supported,
		"note":      snap.Sensors.Note,
		"readings":  readings,
	}
	if snap.Sensors.Source != "" {
		out["source"] = snap.Sensors.Source
	}
	return out
}

func suspiciousProcessesPayload(snap collector.Snapshot) []map[string]any {
	out := make([]map[string]any, 0, len(snap.Suspicious))
	for _, p := range snap.Suspicious {
		row := map[string]any{
			"pid":     p.PID,
			"exe":     p.Exe,
			"reasons": p.Reasons,
		}
		if p.Path != "" {
			row["path"] = p.Path
		}
		if p.CPUPercent > 0 {
			row["cpu_percent"] = p.CPUPercent
		}
		out = append(out, row)
	}
	return out
}

func usbPayload(snap collector.Snapshot) map[string]any {
	devices := make([]map[string]any, 0, len(snap.USB.Devices))
	for _, d := range snap.USB.Devices {
		devices = append(devices, map[string]any{
			"name":      d.Name,
			"kind":      d.Kind,
			"device_id": d.DeviceID,
		})
	}
	return map[string]any{
		"ports_total":             snap.USB.PortsTotal,
		"ports_used":              snap.USB.PortsUsed,
		"ports_empty":             snap.USB.PortsEmpty,
		"removable_storage_count": snap.USB.RemovableStorageCount,
		"has_removable_storage":   snap.USB.HasRemovableStorage,
		"printer_count":           snap.USB.PrinterCount,
		"estimated":               snap.USB.Estimated,
		"note":                    snap.USB.Note,
		"devices":                 devices,
	}
}
