//go:build windows

package collector

import (
	"math"
	"strings"

	"github.com/yusufpapurcu/wmi"
)

const maxSensorReadings = 40

type msAcpiThermalZoneTemperature struct {
	InstanceName       string
	CurrentTemperature uint32
}

type lhmSensorRow struct {
	Name       string
	SensorType string
	Value      float32
}

// collectSensors reads CPU temperature and fan RPM via WMI.
// Priority: LibreHardwareMonitor -> OpenHardwareMonitor -> ACPI thermal zone.
func collectSensors() Sensors {
	for _, src := range []struct {
		code string
		ns   string
	}{
		{code: "lhm", ns: `root\LibreHardwareMonitor`},
		{code: "ohm", ns: `root\OpenHardwareMonitor`},
	} {
		if readings := queryHardwareMonitorWMI(src.ns); len(readings) > 0 {
			return Sensors{
				Supported: true,
				Source:    src.code,
				Readings:  readings,
			}
		}
	}

	return collectACPISensors()
}

func queryHardwareMonitorWMI(namespace string) []SensorReading {
	var rows []lhmSensorRow
	err := wmi.QueryNamespace(
		"SELECT Name, SensorType, Value FROM Sensor WHERE SensorType = 'Temperature' OR SensorType = 'Fan'",
		&rows,
		namespace,
	)
	if err != nil || len(rows) == 0 {
		return nil
	}

	out := make([]SensorReading, 0, len(rows))
	for _, row := range rows {
		if len(out) >= maxSensorReadings {
			break
		}
		if r, ok := normalizeLHMSensor(row.Name, row.SensorType, float64(row.Value)); ok {
			out = append(out, r)
		}
	}
	return out
}

func normalizeLHMSensor(name, sensorType string, value float64) (SensorReading, bool) {
	if math.IsNaN(value) || math.IsInf(value, 0) {
		return SensorReading{}, false
	}
	label := strings.TrimSpace(name)
	if label == "" {
		label = sensorType
	}
	switch strings.ToLower(strings.TrimSpace(sensorType)) {
	case "temperature":
		if value <= -50 || value >= 150 {
			return SensorReading{}, false
		}
		return SensorReading{
			Name:         label,
			Kind:         "temperature",
			TemperatureC: math.Round(value*10) / 10,
		}, true
	case "fan":
		if value < 0 {
			return SensorReading{}, false
		}
		return SensorReading{
			Name: label,
			Kind: "fan",
			RPM:  math.Round(value),
		}, true
	default:
		return SensorReading{}, false
	}
}

func collectACPISensors() Sensors {
	sensors := Sensors{Readings: []SensorReading{}}

	var zones []msAcpiThermalZoneTemperature
	err := wmi.QueryNamespace(
		"SELECT InstanceName, CurrentTemperature FROM MSAcpi_ThermalZoneTemperature",
		&zones,
		`root\WMI`,
	)
	if err != nil || len(zones) == 0 {
		sensors.Note = "Sensor suhu ACPI tidak tersedia di perangkat ini. Untuk suhu CPU & Fan RPM akurat, jalankan LibreHardwareMonitor di PC ini."
		return sensors
	}

	for _, z := range zones {
		if z.CurrentTemperature == 0 {
			continue
		}
		celsius := kelvinTenthsToCelsius(z.CurrentTemperature)
		if celsius <= -50 || celsius >= 150 {
			// Guard against bogus firmware values seen on some boards.
			continue
		}
		sensors.Readings = append(sensors.Readings, SensorReading{
			Name:         firstNonEmpty(cleanWMI(z.InstanceName), "ThermalZone"),
			Kind:         "temperature",
			TemperatureC: celsius,
		})
	}

	if len(sensors.Readings) == 0 {
		sensors.Note = "Zona termal ACPI terdeteksi tapi nilainya tidak valid/nol."
		return sensors
	}

	sensors.Supported = true
	sensors.Source = "acpi"
	return sensors
}
