//go:build windows

package commands

import (
	"fmt"
	"os/exec"
)

func restartPC() error {
	out, err := exec.Command("shutdown.exe", "/r", "/t", "10", "/c", "Restart jarak jauh oleh IT SIDAI").CombinedOutput()
	if err != nil {
		return fmt.Errorf("shutdown.exe failed: %w (%s)", err, string(out))
	}
	return nil
}
