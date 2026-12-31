package main

import (
	"bufio"
	"database/sql"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"time"
	"unsafe"

	"golang.org/x/sys/unix"
)

// startNotificationWatcher observes desktop notifications (dunst, mako, swaync,
// etc.) on the session DBus via `dbus-monitor`.
func startNotificationWatcher(db *sql.DB) {
	logInfo("Initializing desktop notification watcher (dbus-monitor)...")

	if _, err := exec.LookPath("dbus-monitor"); err != nil {
		logError("dbus-monitor not found on PATH; desktop notifications will not be tracked. Install the 'dbus' package to enable this.")
		return
	}

	for {
		if err := runNotificationMonitor(db); err != nil {
			logError("Notification watcher error (will retry in 10s): %v", err)
		}
		time.Sleep(10 * time.Second)
	}
}

func runNotificationMonitor(db *sql.DB) error {
	cmd := exec.Command("dbus-monitor", "--session",
		"interface='org.freedesktop.Notifications',member='Notify',eavesdrop=true")

	stdout, err := cmd.StdoutPipe()
	if err != nil {
		return fmt.Errorf("failed to attach to dbus-monitor stdout: %w", err)
	}
	if err := cmd.Start(); err != nil {
		return fmt.Errorf("failed to start dbus-monitor: %w", err)
	}

	scanner := bufio.NewScanner(stdout)
	scanner.Buffer(make([]byte, 64*1024), 1024*1024)

	stringArgRe := regexp.MustCompile(`^string "(.*)"$`)
	inCall := false
	argIdx := 0
	var appName, summary, body string

	flush := func() {
		if appName != "" || summary != "" || body != "" {
			content := fmt.Sprintf("Notification from %s: %s - %s", appName, summary, body)
			logEvent(db, "notification", appName, content)
		}
		appName, summary, body = "", "", ""
		argIdx = 0
		inCall = false
	}

	for scanner.Scan() {
		line := scanner.Text()
		trimmed := strings.TrimSpace(line)

		if strings.HasPrefix(trimmed, "method call") {
			if inCall {
				flush()
			}
			if strings.Contains(line, "member=Notify") {
				inCall = true
				argIdx = 0
			}
			continue
		}
		if !inCall {
			continue
		}

		leading := len(line) - len(strings.TrimLeft(line, " "))
		if leading == 0 {
			flush()
			continue
		}
		if leading == 3 {
			argIdx++
			if m := stringArgRe.FindStringSubmatch(trimmed); m != nil {
				switch argIdx {
				case 1:
					appName = m[1]
				case 4:
					summary = m[1]
				case 5:
					body = m[1]
				}
			}
		}
	}
	flush()

	if err := cmd.Wait(); err != nil {
		return fmt.Errorf("dbus-monitor exited: %w", err)
	}
	return scanner.Err()
}

// startFileWatcher observes shallow file creation/deletion in common user
// directories via Linux inotify with path+mask debouncing and bounded state.
func startFileWatcher(db *sql.DB) {
	home, err := os.UserHomeDir()
	if err != nil {
		logError("Could not determine home directory; file tracking disabled: %v", err)
		return
	}

	watchDirs := []string{
		filepath.Join(home, "Downloads"),
		filepath.Join(home, "Documents"),
		filepath.Join(home, "Desktop"),
	}

	fd, err := unix.InotifyInit1(unix.IN_NONBLOCK)
	if err != nil {
		logError("Failed to initialize inotify; file tracking disabled: %v", err)
		return
	}
	defer unix.Close(fd)

	watchToDir := make(map[int32]string)
	const flags = unix.IN_CREATE | unix.IN_MOVED_TO | unix.IN_DELETE | unix.IN_MOVED_FROM | unix.IN_DELETE_SELF | unix.IN_MOVE_SELF

	for _, dir := range watchDirs {
		if fi, err := os.Stat(dir); err != nil || !fi.IsDir() {
			continue
		}
		wd, err := unix.InotifyAddWatch(fd, dir, flags)
		if err != nil {
			logError("Failed to watch directory %s: %v", dir, err)
			continue
		}
		watchToDir[int32(wd)] = dir
		logInfo("Watching directory for file changes: %s", dir)
	}

	lastLogged := make(map[string]time.Time)
	buf := make([]byte, 4096)
	lastRearm := time.Time{}
	for {
		if time.Since(lastRearm) > 5*time.Second {
			lastRearm = time.Now()
			for _, dir := range watchDirs {
				found := false
				for _, active := range watchToDir {
					if active == dir {
						found = true
					}
				}
				if !found {
					if wd, err := unix.InotifyAddWatch(fd, dir, flags); err == nil {
						watchToDir[int32(wd)] = dir
					}
				}
			}
		}
		n, err := unix.Read(fd, buf)
		if err != nil {
			if err == unix.EAGAIN {
				time.Sleep(500 * time.Millisecond)
				continue
			}
			logError("inotify read error (will retry): %v", err)
			time.Sleep(2 * time.Second)
			continue
		}

		offset := 0
		for offset+int(unix.SizeofInotifyEvent) <= n {
			raw := (*unix.InotifyEvent)(unsafe.Pointer(&buf[offset]))
			nameLen := int(raw.Len)
			var name string
			if nameLen > 0 && offset+int(unix.SizeofInotifyEvent)+nameLen <= n {
				nameBytes := buf[offset+int(unix.SizeofInotifyEvent) : offset+int(unix.SizeofInotifyEvent)+nameLen]
				name = strings.TrimRight(string(nameBytes), "\x00")
			}
			if raw.Mask&unix.IN_Q_OVERFLOW != 0 {
				logError("File event queue overflow; capture is incomplete")
			}
			if raw.Mask&(unix.IN_IGNORED|unix.IN_DELETE_SELF|unix.IN_MOVE_SELF) != 0 {
				delete(watchToDir, raw.Wd)
				unix.InotifyRmWatch(fd, uint32(raw.Wd))
			}
			dir := watchToDir[raw.Wd]
			offset += int(unix.SizeofInotifyEvent) + nameLen

			if name == "" || dir == "" {
				continue
			}

			fullPath := filepath.Join(dir, name)
			debounceKey := fmt.Sprintf("%s:%d", fullPath, raw.Mask)
			if len(lastLogged) > 1024 {
				for key, t := range lastLogged {
					if time.Since(t) > 3*time.Second {
						delete(lastLogged, key)
					}
				}
			}
			if t, ok := lastLogged[debounceKey]; ok && time.Since(t) < 200*time.Millisecond {
				continue
			}
			if len(lastLogged) >= 2048 {
				clear(lastLogged)
			}
			lastLogged[debounceKey] = time.Now()

			var action string
			switch {
			case raw.Mask&unix.IN_CREATE != 0 || raw.Mask&unix.IN_MOVED_TO != 0:
				action = "created"
			case raw.Mask&unix.IN_DELETE != 0 || raw.Mask&unix.IN_MOVED_FROM != 0:
				action = "removed"
			default:
				continue
			}
			logEvent(db, "file", filepath.Base(dir), fmt.Sprintf("File %s: %s", action, fullPath))
		}
	}
}
