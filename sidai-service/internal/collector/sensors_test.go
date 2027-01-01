package collector

import "testing"

func TestKelvinTenthsToCelsius(t *testing.T) {
	t.Parallel()

	// 3131 tenths-Kelvin ≈ 313.1K, a typical idle CPU thermal zone reading.
	got := kelvinTenthsToCelsius(3131)
	if diff := got - 39.9; diff < -0.15 || diff > 0.15 {
		t.Fatalf("kelvinTenthsToCelsius(3131) = %v, want ~39.9", got)
	}

	// 0 raw (absolute zero) should not be treated as a plausible reading by
	// callers, but the conversion itself must not panic and stays in range.
	if got := kelvinTenthsToCelsius(0); got < -273.2 || got > -273.1 {
		t.Fatalf("kelvinTenthsToCelsius(0) = %v, want ~-273.15", got)
	}
}

func TestNormalizeLHMSensor(t *testing.T) {
	t.Parallel()

	r, ok := normalizeLHMSensor("CPU Package", "Temperature", 64.26)
	if !ok || r.Kind != "temperature" || r.TemperatureC != 64.3 {
		t.Fatalf("unexpected temp reading: ok=%v reading=%+v", ok, r)
	}

	if _, ok := normalizeLHMSensor("Bad", "Temperature", 200); ok {
		t.Fatalf("expected out-of-range temperature to be rejected")
	}

	// 0 RPM must be kept so dead fans are visible in SIDAI dashboard.
	f0, ok := normalizeLHMSensor("CPU Fan", "Fan", 0)
	if !ok || f0.Kind != "fan" || f0.RPM != 0 {
		t.Fatalf("expected 0 RPM fan reading to be kept: ok=%v reading=%+v", ok, f0)
	}

	if _, ok := normalizeLHMSensor("Bad Fan", "Fan", -10); ok {
		t.Fatalf("expected negative RPM to be rejected")
	}
}
