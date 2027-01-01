//go:build !windows

package commands

import "errors"

func restartPC() error {
	return errors.New("restart_pc only supported on windows")
}
