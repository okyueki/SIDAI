//go:build !windows

package commands

import "errors"

// CaptureScreenToFile is only implemented on Windows.
func CaptureScreenToFile(_ string) error {
	return errors.New("native screen capture only supported on windows")
}

// CaptureStreamToStdout is only implemented on Windows.
func CaptureStreamToStdout() error {
	return errors.New("native screen stream only supported on windows")
}
