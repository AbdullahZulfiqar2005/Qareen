package main

import (
	"context"
	"database/sql"
	"encoding/json"
	"fmt"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

func getActiveWindow() (string, string, error) {
	ctx, cancel := context.WithTimeout(context.Background(), 3*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, "hyprctl", "activewindow", "-j").Output()
	if err != nil {
		return "", "", err
	}
	var window struct {
		Class string `json:"class"`
		Title string `json:"title"`
	}
	err = json.Unmarshal(out, &window)
	return window.Class, window.Title, err
}

func getFirefoxTabs() ([]TabInfo, error) {
	resp, err := http.Get(ServerURL + "/firefox-tabs")
	if err != nil {
		return nil, err
	}
	defer resp.Body.Close()
	var res struct {
		Tabs []TabInfo `json:"tabs"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&res); err != nil {
		return nil, err
	}
	return res.Tabs, nil
}

// scanFirefoxHistory opens placesPath read-only (via SQLite URI mode=ro so it
// never blocks or is blocked by Firefox's own writer) and logs any visits
// newer than sinceMicros. Returns the latest visit timestamp seen and
// whether the scan succeeded. On failure retain the cursor; never copy a live
// SQLite database without its WAL.
func scanFirefoxHistory(placesPath string, sinceMicros int64, db *sql.DB) (int64, bool) {
	dsn := fmt.Sprintf("file:%s?mode=ro", placesPath)
	roDb, err := sql.Open("sqlite", dsn)
	if err != nil {
		return 0, false
	}
	defer roDb.Close()

	rows, err := roDb.Query(`
		SELECT h.visit_date, p.url, p.title
		FROM moz_historyvisits h
		JOIN moz_places p ON h.place_id = p.id
		WHERE h.visit_date >= ?
		ORDER BY h.visit_date ASC`, sinceMicros)
	if err != nil {
		return 0, false
	}
	defer rows.Close()

	var latestVisit int64
	for rows.Next() {
		var visitDate int64
		var url, title sql.NullString
		if err := rows.Scan(&visitDate, &url, &title); err == nil {
			tStr := title.String
			if tStr == "" {
				tStr = url.String
			}
			if !persistEvent(db, "history", "firefox", fmt.Sprintf("Visited webpage: %s (URL: %s)", tStr, url.String), time.UnixMicro(visitDate).UTC(), fmt.Sprintf("%d:%s", visitDate, url.String)) {
				return latestVisit, false
			}
			latestVisit = visitDate
		}
	}
	return latestVisit, rows.Err() == nil
}

func findFirefoxProfile() (string, error) {
	if path := os.Getenv("QAREEN_FIREFOX_PROFILE"); path != "" {
		return path, nil
	}
	home, _ := os.UserHomeDir()
	roots := []string{
		filepath.Join(home, ".mozilla/firefox"),
		filepath.Join(home, "snap/firefox/common/.mozilla/firefox"),
		filepath.Join(home, ".var/app/org.mozilla.firefox/.mozilla/firefox"),
	}
	var candidates []string
	for _, root := range roots {
		data, err := os.ReadFile(filepath.Join(root, "profiles.ini"))
		if err != nil {
			continue
		}
		sections := parseINI(string(data))
		for name, values := range sections {
			if strings.HasPrefix(name, "Install") && values["Default"] != "" {
				return filepath.Join(root, values["Default"]), nil
			}
		}
		for name, values := range sections {
			if !strings.HasPrefix(name, "Profile") || values["Path"] == "" {
				continue
			}
			path := values["Path"]
			if values["IsRelative"] != "0" {
				path = filepath.Join(root, path)
			}
			if values["Default"] == "1" {
				return path, nil
			}
			candidates = append(candidates, path)
		}
	}
	if len(candidates) == 1 {
		return candidates[0], nil
	}
	return "", fmt.Errorf("set QAREEN_FIREFOX_PROFILE to select a profile")
}
