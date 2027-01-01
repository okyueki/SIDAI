//go:build windows

package commands

import (
	"encoding/base64"
	"encoding/binary"
	"fmt"
	"image"
	_ "image/jpeg"
	"io"
	"os"
	"path/filepath"
	"unsafe"

	"golang.org/x/sys/windows"
)

type DesktopCapture struct {
	Format     string
	Width      int
	Height     int
	SizeBytes  int
	ImageBytes []byte
}

func StreamDesktop(onFrame func(jpegBytes []byte) (stop bool, err error)) error {
	sessionIDs, err := activeUserSessionIDs()
	if err != nil {
		return err
	}
	if len(sessionIDs) == 0 {
		return fmt.Errorf("no active user session for desktop stream")
	}
	return streamDesktopInUserSession(sessionIDs[0], onFrame)
}

func streamDesktopInUserSession(sessionID uint32, onFrame func(jpegBytes []byte) (stop bool, err error)) error {
	var userToken windows.Token
	r, _, err := procWTSQueryUserToken.Call(uintptr(sessionID), uintptr(unsafe.Pointer(&userToken)))
	if r == 0 {
		return fmt.Errorf("WTSQueryUserToken: %w", err)
	}
	defer userToken.Close()

	primary, err := duplicatePrimaryToken(userToken)
	if err != nil {
		return err
	}
	defer primary.Close()

	selfExe, err := os.Executable()
	if err != nil {
		return fmt.Errorf("os.Executable: %w", err)
	}
	cmdLine, err := windows.UTF16PtrFromString(fmt.Sprintf(`"%s" -capture-stream`, selfExe))
	if err != nil {
		return err
	}

	var env *uint16
	if er, _, e := procCreateEnvironmentBlock.Call(uintptr(unsafe.Pointer(&env)), uintptr(primary), 0); er == 0 {
		return fmt.Errorf("CreateEnvironmentBlock: %w", e)
	}
	defer procDestroyEnvironmentBlock.Call(uintptr(unsafe.Pointer(env)))

	var readPipe, writePipe windows.Handle
	sa := windows.SecurityAttributes{Length: uint32(unsafe.Sizeof(windows.SecurityAttributes{})), InheritHandle: 1}
	if err := windows.CreatePipe(&readPipe, &writePipe, &sa, 0); err != nil {
		return fmt.Errorf("CreatePipe: %w", err)
	}
	_ = windows.SetHandleInformation(readPipe, windows.HANDLE_FLAG_INHERIT, 0)

	var si windows.StartupInfo
	si.Cb = uint32(unsafe.Sizeof(si))
	si.Flags = windows.STARTF_USESHOWWINDOW | windows.STARTF_USESTDHANDLES
	si.ShowWindow = windows.SW_HIDE
	si.StdOutput = writePipe
	desktop, _ := windows.UTF16PtrFromString(`winsta0\default`)
	si.Desktop = desktop

	var pi windows.ProcessInformation
	flags := uint32(createUnicodeEnvironment | createNoWindow)
	err = windows.CreateProcessAsUser(primary, nil, cmdLine, nil, nil, true, flags, env, nil, &si, &pi)
	_ = windows.CloseHandle(writePipe) // parent does not write
	if err != nil {
		_ = windows.CloseHandle(readPipe)
		return fmt.Errorf("CreateProcessAsUser: %w", err)
	}
	defer func() {
		_ = windows.TerminateProcess(pi.Process, 0)
		_ = windows.CloseHandle(pi.Thread)
		_ = windows.CloseHandle(pi.Process)
	}()

	reader := os.NewFile(uintptr(readPipe), "sidai-stream-pipe")
	defer reader.Close()

	var hdr [4]byte
	var frameBuf []byte
	for {
		if _, err := io.ReadFull(reader, hdr[:]); err != nil {
			return nil
		}
		n := binary.BigEndian.Uint32(hdr[:])
		if n == 0 || n > 2*1024*1024 {
			return fmt.Errorf("invalid frame length %d", n)
		}
		if cap(frameBuf) < int(n) {
			frameBuf = make([]byte, n)
		} else {
			frameBuf = frameBuf[:n]
		}
		if _, err := io.ReadFull(reader, frameBuf); err != nil {
			return nil
		}
		stop, err := onFrame(frameBuf)
		if err != nil || stop {
			return err
		}
	}
}

func CaptureDesktop() (DesktopCapture, error) {
	return captureDesktop()
}

func captureDesktop() (DesktopCapture, error) {
	sessionIDs, err := activeUserSessionIDs()
	if err != nil {
		return DesktopCapture{}, err
	}
	if len(sessionIDs) == 0 {
		return DesktopCapture{}, fmt.Errorf("no active user session for desktop capture")
	}

	var lastErr error
	for _, sessionID := range sessionIDs {
		cap, err := captureDesktopInUserSession(sessionID)
		if err == nil {
			return cap, nil
		}
		lastErr = err
	}
	if lastErr == nil {
		lastErr = fmt.Errorf("desktop capture failed")
	}
	return DesktopCapture{}, lastErr
}

func captureDesktopInUserSession(sessionID uint32) (DesktopCapture, error) {
	var userToken windows.Token
	r, _, err := procWTSQueryUserToken.Call(uintptr(sessionID), uintptr(unsafe.Pointer(&userToken)))
	if r == 0 {
		return DesktopCapture{}, fmt.Errorf("WTSQueryUserToken: %w", err)
	}
	defer userToken.Close()

	primary, err := duplicatePrimaryToken(userToken)
	if err != nil {
		return DesktopCapture{}, err
	}
	defer primary.Close()

	publicDir := os.Getenv("PUBLIC")
	if publicDir == "" {
		publicDir = `C:\Users\Public`
	}
	outPath := filepath.Join(publicDir, fmt.Sprintf("sidai-desktop-%d.jpg", sessionID))
	_ = os.Remove(outPath)
	defer os.Remove(outPath)

	selfExe, err := os.Executable()
	if err != nil {
		return DesktopCapture{}, fmt.Errorf("os.Executable: %w", err)
	}
	cmdLine, err := windows.UTF16PtrFromString(fmt.Sprintf(
		`"%s" -capture "%s"`,
		selfExe,
		outPath,
	))
	if err != nil {
		return DesktopCapture{}, err
	}

	var env *uint16
	if er, _, e := procCreateEnvironmentBlock.Call(uintptr(unsafe.Pointer(&env)), uintptr(primary), 0); er == 0 {
		return DesktopCapture{}, fmt.Errorf("CreateEnvironmentBlock: %w", e)
	}
	defer procDestroyEnvironmentBlock.Call(uintptr(unsafe.Pointer(env)))

	var si windows.StartupInfo
	si.Cb = uint32(unsafe.Sizeof(si))
	si.Flags = windows.STARTF_USESHOWWINDOW
	si.ShowWindow = windows.SW_HIDE
	desktop, _ := windows.UTF16PtrFromString(`winsta0\default`)
	si.Desktop = desktop

	var pi windows.ProcessInformation
	flags := uint32(createUnicodeEnvironment | createNoWindow)
	err = windows.CreateProcessAsUser(primary, nil, cmdLine, nil, nil, false, flags, env, nil, &si, &pi)
	if err != nil {
		return DesktopCapture{}, fmt.Errorf("CreateProcessAsUser: %w", err)
	}
	defer windows.CloseHandle(pi.Thread)
	defer windows.CloseHandle(pi.Process)

	wait, err := windows.WaitForSingleObject(pi.Process, 8000)
	if err != nil {
		return DesktopCapture{}, fmt.Errorf("wait capture helper: %w", err)
	}
	if wait != windows.WAIT_OBJECT_0 {
		_ = windows.TerminateProcess(pi.Process, 1)
		return DesktopCapture{}, fmt.Errorf("capture helper timed out")
	}

	raw, err := os.ReadFile(outPath)
	if err != nil {
		return DesktopCapture{}, fmt.Errorf("read capture jpeg: %w", err)
	}
	if len(raw) < 100 {
		return DesktopCapture{}, fmt.Errorf("capture jpeg too small")
	}

	width, height := 0, 0
	if f, oErr := os.Open(outPath); oErr == nil {
		if cfg, _, dErr := image.DecodeConfig(f); dErr == nil {
			width, height = cfg.Width, cfg.Height
		}
		_ = f.Close()
	}

	return DesktopCapture{
		Format:     "jpeg",
		Width:      width,
		Height:     height,
		SizeBytes:  len(raw),
		ImageBytes: raw,
	}, nil
}

func desktopCaptureResult(cap DesktopCapture) map[string]any {
	return map[string]any{
		"format":       cap.Format,
		"width":        cap.Width,
		"height":       cap.Height,
		"size_bytes":   cap.SizeBytes,
		"image_base64": base64.StdEncoding.EncodeToString(cap.ImageBytes),
	}
}
