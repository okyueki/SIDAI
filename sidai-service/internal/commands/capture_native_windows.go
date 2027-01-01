//go:build windows

package commands

import (
	"bytes"
	"encoding/binary"
	"fmt"
	"hash/fnv"
	"image"
	"image/jpeg"
	"os"
	"time"
	"unsafe"

	"golang.org/x/sys/windows"
)

const (
	smCxScreen   = 0
	smCyScreen   = 1
	srccopy      = 0x00CC0020
	captureBlt   = 0x40000000
	biRGB        = 0
	dibRGBColors = 0
	maxCapWidth  = 1024
	jpegQuality  = 45
)

var (
	modUser32Capture = windows.NewLazySystemDLL("user32.dll")
	modGdi32Capture  = windows.NewLazySystemDLL("gdi32.dll")

	procGetSystemMetrics       = modUser32Capture.NewProc("GetSystemMetrics")
	procGetDC                  = modUser32Capture.NewProc("GetDC")
	procReleaseDC              = modUser32Capture.NewProc("ReleaseDC")
	procCreateCompatibleDC     = modGdi32Capture.NewProc("CreateCompatibleDC")
	procDeleteDC               = modGdi32Capture.NewProc("DeleteDC")
	procCreateCompatibleBitmap = modGdi32Capture.NewProc("CreateCompatibleBitmap")
	procSelectObject           = modGdi32Capture.NewProc("SelectObject")
	procDeleteObject           = modGdi32Capture.NewProc("DeleteObject")
	procBitBlt                 = modGdi32Capture.NewProc("BitBlt")
	procGetDIBits              = modGdi32Capture.NewProc("GetDIBits")
)

type bitmapInfoHeader struct {
	Size          uint32
	Width         int32
	Height        int32
	Planes        uint16
	BitCount      uint16
	Compression   uint32
	SizeImage     uint32
	XPelsPerMeter int32
	YPelsPerMeter int32
	ClrUsed       uint32
	ClrImportant  uint32
}

type bitmapInfo struct {
	Header bitmapInfoHeader
	Colors [1]uint32
}

type gdiCapturer struct {
	w, h      int
	dstW      int
	dstH      int
	raw       []byte
	img       *image.RGBA
	buf       bytes.Buffer
	lastHash  uint64
	hasLast   bool
	hdcScreen uintptr
	hdcMem    uintptr
	hBmp      uintptr
	oldObj    uintptr
}

func newGDICapturer() (*gdiCapturer, error) {
	wRet, _, _ := procGetSystemMetrics.Call(smCxScreen)
	hRet, _, _ := procGetSystemMetrics.Call(smCyScreen)
	w, h := int(wRet), int(hRet)
	if w <= 0 || h <= 0 {
		return nil, fmt.Errorf("invalid screen dimensions %dx%d", w, h)
	}
	hdcScreen, _, err := procGetDC.Call(0)
	if hdcScreen == 0 {
		return nil, fmt.Errorf("GetDC failed: %w", err)
	}
	hdcMem, _, err := procCreateCompatibleDC.Call(hdcScreen)
	if hdcMem == 0 {
		procReleaseDC.Call(0, hdcScreen)
		return nil, fmt.Errorf("CreateCompatibleDC failed: %w", err)
	}
	hBmp, _, err := procCreateCompatibleBitmap.Call(hdcScreen, uintptr(w), uintptr(h))
	if hBmp == 0 {
		procDeleteDC.Call(hdcMem)
		procReleaseDC.Call(0, hdcScreen)
		return nil, fmt.Errorf("CreateCompatibleBitmap failed: %w", err)
	}
	oldObj, _, _ := procSelectObject.Call(hdcMem, hBmp)

	dstW, dstH := w, h
	if dstW > maxCapWidth {
		dstH = (h * maxCapWidth) / w
		dstW = maxCapWidth
	}
	return &gdiCapturer{
		w:         w,
		h:         h,
		dstW:      dstW,
		dstH:      dstH,
		raw:       make([]byte, w*h*4),
		img:       image.NewRGBA(image.Rect(0, 0, dstW, dstH)),
		hdcScreen: hdcScreen,
		hdcMem:    hdcMem,
		hBmp:      hBmp,
		oldObj:    oldObj,
	}, nil
}

func (c *gdiCapturer) Close() {
	if c.oldObj != 0 {
		procSelectObject.Call(c.hdcMem, c.oldObj)
	}
	if c.hBmp != 0 {
		procDeleteObject.Call(c.hBmp)
	}
	if c.hdcMem != 0 {
		procDeleteDC.Call(c.hdcMem)
	}
	if c.hdcScreen != 0 {
		procReleaseDC.Call(0, c.hdcScreen)
	}
}

// grab captures the screen and returns (jpegBytes, changed, err).
// Unchanged frames skip RGBA conversion and JPEG encoding completely.
func (c *gdiCapturer) grab(skipIfSame bool) ([]byte, bool, error) {
	ok, _, err := procBitBlt.Call(
		c.hdcMem, 0, 0, uintptr(c.w), uintptr(c.h),
		c.hdcScreen, 0, 0,
		uintptr(srccopy|captureBlt),
	)
	if ok == 0 {
		return nil, false, fmt.Errorf("BitBlt failed: %w", err)
	}

	bi := bitmapInfo{
		Header: bitmapInfoHeader{
			Size:        uint32(unsafe.Sizeof(bitmapInfoHeader{})),
			Width:       int32(c.w),
			Height:      int32(-c.h),
			Planes:      1,
			BitCount:    32,
			Compression: biRGB,
		},
	}
	lines, _, err := procGetDIBits.Call(
		c.hdcMem,
		c.hBmp,
		0,
		uintptr(c.h),
		uintptr(unsafe.Pointer(&c.raw[0])),
		uintptr(unsafe.Pointer(&bi)),
		dibRGBColors,
	)
	if lines == 0 {
		return nil, false, fmt.Errorf("GetDIBits failed: %w", err)
	}

	if skipIfSame {
		h := sampleHash(c.raw)
		if c.hasLast && h == c.lastHash {
			return nil, false, nil
		}
		c.lastHash = h
		c.hasLast = true
	}

	for dy := 0; dy < c.dstH; dy++ {
		sy := (dy * c.h) / c.dstH
		rowOff := sy * c.w * 4
		for dx := 0; dx < c.dstW; dx++ {
			sx := (dx * c.w) / c.dstW
			srcIdx := rowOff + sx*4
			dstIdx := c.img.PixOffset(dx, dy)
			c.img.Pix[dstIdx+0] = c.raw[srcIdx+2]
			c.img.Pix[dstIdx+1] = c.raw[srcIdx+1]
			c.img.Pix[dstIdx+2] = c.raw[srcIdx+0]
			c.img.Pix[dstIdx+3] = 255
		}
	}

	c.buf.Reset()
	if err := jpeg.Encode(&c.buf, c.img, &jpeg.Options{Quality: jpegQuality}); err != nil {
		return nil, false, fmt.Errorf("encode jpeg: %w", err)
	}
	return c.buf.Bytes(), true, nil
}

func sampleHash(raw []byte) uint64 {
	h := fnv.New64a()
	// Sample ~1024 evenly spaced 4-byte pixels (<0.2ms on 1080p).
	step := len(raw) / 1024
	if step < 4 {
		step = 4
	}
	step -= step % 4
	for i := 0; i+4 <= len(raw); i += step {
		_, _ = h.Write(raw[i : i+4])
	}
	return h.Sum64()
}

// CaptureScreenToFile captures a single JPEG frame directly to outPath.
func CaptureScreenToFile(outPath string) error {
	capObj, err := newGDICapturer()
	if err != nil {
		return err
	}
	defer capObj.Close()
	data, _, err := capObj.grab(false)
	if err != nil {
		return err
	}
	return os.WriteFile(outPath, data, 0o600)
}

// CaptureStreamToStdout runs a persistent RAM-only capture loop writing
// length-prefixed JPEG frames ([uint32 BE len][bytes]) to stdout.
// Exits cleanly when the parent closes the pipe.
func CaptureStreamToStdout() error {
	capObj, err := newGDICapturer()
	if err != nil {
		return err
	}
	defer capObj.Close()

	var hdr [4]byte
	for {
		started := time.Now()
		data, changed, err := capObj.grab(true)
		if err != nil {
			return err
		}
		if changed && len(data) > 0 {
			binary.BigEndian.PutUint32(hdr[:], uint32(len(data)))
			if _, err := os.Stdout.Write(hdr[:]); err != nil {
				return nil // pipe closed by parent
			}
			if _, err := os.Stdout.Write(data); err != nil {
				return nil // pipe closed by parent
			}
		}
		// ~8 fps max while active, near-zero CPU when screen is static.
		if elapsed := time.Since(started); elapsed < 125*time.Millisecond {
			time.Sleep(125*time.Millisecond - elapsed)
		}
	}
}
