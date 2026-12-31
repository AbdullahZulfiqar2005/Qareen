package main

import (
	"bytes"
	"context"
	"database/sql"
	"encoding/binary"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"time"
)

type HyprBind struct {
	Locked     bool   `json:"locked"`
	Mouse      bool   `json:"mouse"`
	Release    bool   `json:"release"`
	Repeat     bool   `json:"repeat"`
	Modmask    int    `json:"modmask"`
	Key        string `json:"key"`
	Keycode    int    `json:"keycode"`
	Dispatcher string `json:"dispatcher"`
	Arg        string `json:"arg"`
}

type inputEvent struct {
	TimeSec  int64
	TimeUsec int64
	Type     uint16
	Code     uint16
	Value    int32
}

var (
	activeModifiers int
	cachedBinds     []HyprBind
	bindsMutex      sync.RWMutex
)

func startKeybindTracker(db *sql.DB) {
	logInfo("Initializing Hyprland keybind tracker...")
	go refreshBindsLoop()

	activeReaders := make(map[string]bool)
	var readersMutex sync.Mutex
	eventChan := make(chan inputEvent, 100)

	for {
		devices, err := findKeyboardDevices()
		if err == nil {
			readersMutex.Lock()
			for _, devPath := range devices {
				if !activeReaders[devPath] {
					activeReaders[devPath] = true
					go func(path string) {
						defer func() {
							readersMutex.Lock()
							delete(activeReaders, path)
							readersMutex.Unlock()
						}()
						readInputEvents(path, eventChan)
					}(devPath)
				}
			}
			readersMutex.Unlock()
		}
		select {
		case ev := <-eventChan:
			handleInputEvent(db, ev)
		case <-time.After(10 * time.Second):
		}
	}
}

func refreshBindsLoop() {
	for {
		refreshBinds()
		time.Sleep(60 * time.Second)
	}
}

func refreshBinds() {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "hyprctl", "binds", "-j")
	var out bytes.Buffer
	cmd.Stdout = &out
	if err := cmd.Run(); err != nil {
		logError("Failed to fetch Hyprland binds: %v", err)
		return
	}

	var binds []HyprBind
	if err := json.Unmarshal(out.Bytes(), &binds); err != nil {
		logError("Failed to parse Hyprland binds JSON: %v", err)
		return
	}

	bindsMutex.Lock()
	cachedBinds = binds
	bindsMutex.Unlock()
}

func findKeyboardDevices() ([]string, error) {
	var kbdDevices []string
	baseDir := "/dev/input/by-path"
	if files, err := os.ReadDir(baseDir); err == nil {
		for _, f := range files {
			if strings.HasSuffix(f.Name(), "-event-kbd") {
				kbdDevices = append(kbdDevices, filepath.Join(baseDir, f.Name()))
			}
		}
	}
	if len(kbdDevices) == 0 {
		if files, err := os.ReadDir("/dev/input"); err == nil {
			for _, f := range files {
				if strings.HasPrefix(f.Name(), "event") {
					kbdDevices = append(kbdDevices, filepath.Join("/dev/input", f.Name()))
				}
			}
		}
	}
	return kbdDevices, nil
}

func readInputEvents(devPath string, eventChan chan inputEvent) {
	file, err := os.Open(devPath)
	if err != nil {
		return
	}
	defer file.Close()

	buf := make([]byte, 24)
	for {
		n, err := file.Read(buf)
		if err != nil {
			return
		}
		if n == 24 {
			var ev inputEvent
			ev.TimeSec = int64(binary.LittleEndian.Uint64(buf[0:8]))
			ev.TimeUsec = int64(binary.LittleEndian.Uint64(buf[8:16]))
			ev.Type = binary.LittleEndian.Uint16(buf[16:18])
			ev.Code = binary.LittleEndian.Uint16(buf[18:20])
			ev.Value = int32(binary.LittleEndian.Uint32(buf[20:24]))
			eventChan <- ev
		}
	}
}

func isModifier(code uint16) bool {
	switch code {
	case 42, 54, 29, 97, 56, 100, 125, 126, 58:
		return true
	}
	return false
}

func getModifierBit(code uint16) int {
	switch code {
	case 42, 54: // Shift
		return 1
	case 58: // Caps Lock
		return 2
	case 29, 97: // Control
		return 4
	case 56, 100: // Alt
		return 8
	case 125, 126: // Super
		return 64
	}
	return 0
}

func handleInputEvent(db *sql.DB, ev inputEvent) {
	if ev.Type != 1 {
		return
	}
	if isModifier(ev.Code) {
		if ev.Code == 58 {
			return
		}
		if ev.Value == 1 {
			pressedModifiers[ev.Code] = true
		} else if ev.Value == 0 {
			delete(pressedModifiers, ev.Code)
		}
		activeModifiers = 0
		for code := range pressedModifiers {
			activeModifiers |= getModifierBit(code)
		}
	} else if ev.Value == 1 {
		if key := translateKeycode(ev.Code); key != "" {
			matchAndLogKeybind(db, activeModifiers, key)
		}
	}
}

func matchAndLogKeybind(db *sql.DB, modmask int, key string) {
	bindsMutex.RLock()
	defer bindsMutex.RUnlock()

	for _, bind := range cachedBinds {
		if bind.Modmask == modmask && strings.ToLower(bind.Key) == key {
			keybindText := getFriendlyKeybindText(modmask, key)
			actionText := bind.Dispatcher
			if bind.Arg != "" {
				actionText += " " + bind.Arg
			}
			logText := fmt.Sprintf("Keybind triggered: %s -> %s", keybindText, actionText)
			logInfo("Keybind matched")
			logEvent(db, "keybind", "hyprland", logText)
			break
		}
	}
}

func getFriendlyKeybindText(modmask int, key string) string {
	var parts []string
	if (modmask & 64) != 0 {
		parts = append(parts, "SUPER")
	}
	if (modmask & 4) != 0 {
		parts = append(parts, "CTRL")
	}
	if (modmask & 8) != 0 {
		parts = append(parts, "ALT")
	}
	if (modmask & 1) != 0 {
		parts = append(parts, "SHIFT")
	}
	parts = append(parts, strings.ToUpper(key))
	return strings.Join(parts, " + ")
}

func sendKeybindNotification(keybind, dispatcher, arg string) {
	actionText := dispatcher
	if arg != "" {
		actionText += " " + arg
	}
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, "notify-send", "-a", "Qareen", "-i", "keyboard", keybind, "Action: "+actionText)
	cmd.Run()
}

func translateKeycode(code uint16) string {
	switch code {
	case 1:
		return "escape"
	case 2:
		return "1"
	case 3:
		return "2"
	case 4:
		return "3"
	case 5:
		return "4"
	case 6:
		return "5"
	case 7:
		return "6"
	case 8:
		return "7"
	case 9:
		return "8"
	case 10:
		return "9"
	case 11:
		return "0"
	case 12:
		return "minus"
	case 13:
		return "equal"
	case 14:
		return "backspace"
	case 15:
		return "tab"
	case 16:
		return "q"
	case 17:
		return "w"
	case 18:
		return "e"
	case 19:
		return "r"
	case 20:
		return "t"
	case 21:
		return "y"
	case 22:
		return "u"
	case 23:
		return "i"
	case 24:
		return "o"
	case 25:
		return "p"
	case 26:
		return "bracketleft"
	case 27:
		return "bracketright"
	case 28:
		return "enter"
	case 30:
		return "a"
	case 31:
		return "s"
	case 32:
		return "d"
	case 33:
		return "f"
	case 34:
		return "g"
	case 35:
		return "h"
	case 36:
		return "j"
	case 37:
		return "k"
	case 38:
		return "l"
	case 39:
		return "semicolon"
	case 40:
		return "apostrophe"
	case 41:
		return "grave"
	case 43:
		return "backslash"
	case 44:
		return "z"
	case 45:
		return "x"
	case 46:
		return "c"
	case 47:
		return "v"
	case 48:
		return "b"
	case 49:
		return "n"
	case 50:
		return "m"
	case 51:
		return "comma"
	case 52:
		return "period"
	case 53:
		return "slash"
	case 57:
		return "space"
	case 59:
		return "f1"
	case 60:
		return "f2"
	case 61:
		return "f3"
	case 62:
		return "f4"
	case 63:
		return "f5"
	case 64:
		return "f6"
	case 65:
		return "f7"
	case 66:
		return "f8"
	case 67:
		return "f9"
	case 68:
		return "f10"
	case 87:
		return "f11"
	case 88:
		return "f12"
	case 103:
		return "up"
	case 105:
		return "left"
	case 106:
		return "right"
	case 108:
		return "down"
	case 113:
		return "xf86audiosplay"
	case 114:
		return "xf86audiolowervolume"
	case 115:
		return "xf86audioraisevolume"
	case 163:
		return "xf86audionext"
	case 164:
		return "xf86audioplay"
	case 165:
		return "xf86audioprev"
	case 166:
		return "xf86audiostop"
	case 224:
		return "xf86monbrightnessdown"
	case 225:
		return "xf86monbrightnessup"
	}
	return ""
}
