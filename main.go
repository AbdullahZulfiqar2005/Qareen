package main

import (
	"database/sql"
	"embed"
	"encoding/json"
	"fmt"
	"io/fs"
	"net/http"
	"os"
	"os/signal"
	"path/filepath"
	"strconv"
	"strings"
	"syscall"
	"time"

	_ "github.com/glebarez/go-sqlite"
)

// Global Configuration
const (
	ServerPort    = "2846"
	ServerURL     = "http://127.0.0.1:" + ServerPort
	DashboardPort = "2847"
	GroqModel     = "llama-3.3-70b-versatile"
	EmbedDim      = 384 // output dimension of the all-MiniLM-L6-v2 sentence embedding model
)

//go:embed dashboard/*
var dashboardFS embed.FS

// ANSI Colors
const (
	Blue    = "\033[94m"
	Green   = "\033[92m"
	Yellow  = "\033[93m"
	Red     = "\033[91m"
	Magenta = "\033[95m"
	Cyan    = "\033[96m"
	Gray    = "\033[90m"
	Bold    = "\033[1m"
	Reset   = "\033[0m"
)

type Event struct {
	ID        int
	Timestamp string
	Type      string
	App       string
	Content   string
	Embedding []float64
}

type TabInfo struct {
	Title string `json:"title"`
	URL   string `json:"url"`
}

type SimilarityMatch struct {
	Event Event
	Score float64
}

type WikiResult struct {
	Content string `json:"content"`
	Source  string `json:"source"`
}

func loadDotEnv() {
	var candidates []string
	if v := os.Getenv("QAREEN_ENV_FILE"); v != "" {
		candidates = append(candidates, v)
	}
	if home, err := os.UserHomeDir(); err == nil {
		candidates = append(candidates, filepath.Join(home, ".config", "qareen", ".env"))
		candidates = append(candidates, filepath.Join(home, ".qareen.env"))
	}
	candidates = append(candidates, ".env")

	for _, path := range candidates {
		data, err := os.ReadFile(path)
		if err != nil {
			continue
		}
		for _, line := range strings.Split(string(data), "\n") {
			line = strings.TrimSpace(line)
			if line == "" || strings.HasPrefix(line, "#") {
				continue
			}
			line = strings.TrimPrefix(line, "export ")
			parts := strings.SplitN(line, "=", 2)
			if len(parts) != 2 {
				continue
			}
			key := strings.TrimSpace(parts[0])
			val := strings.Trim(strings.TrimSpace(parts[1]), `"'`)
			if key == "" {
				continue
			}
			if _, exists := os.LookupEnv(key); !exists && val != "" {
				os.Setenv(key, val)
			}
		}
		break
	}
}

func main() {
	syscall.Umask(0077)
	loadDotEnv()

	if len(os.Args) < 2 {
		printUsage()
		return
	}

	command := os.Args[1]
	switch command {
	case "token":
		role := "admin"
		if len(os.Args) > 2 {
			role = os.Args[2]
		}
		if role != "admin" && role != "ingest" {
			fmt.Fprintln(os.Stderr, "role must be admin or ingest")
			os.Exit(1)
		}
		content, err := os.ReadFile(filepath.Join(qareenDataDir(), role+".token"))
		if err != nil {
			fmt.Fprintln(os.Stderr, "Start the service first")
			os.Exit(1)
		}
		fmt.Println(strings.TrimSpace(string(content)))
	case "doctor":
		runDoctor()
	case "pause", "resume":
		if err := callAPI("POST", "/api/settings", map[string]interface{}{"paused": command == "pause"}, nil); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
	case "export":
		var result interface{}
		if err := callAPI("GET", "/api/export", nil, &result); err != nil {
			fmt.Fprintln(os.Stderr, err)
			os.Exit(1)
		}
		json.NewEncoder(os.Stdout).Encode(result)
	case "start":
		startDaemon()
	case "stop":
		stopDaemon()
	case "status":
		statusDaemon()
	case "run-daemon":
		os.Exit(runDaemonLoop())
	case "query":
		if len(os.Args) < 3 {
			fmt.Println("Error: Query text required. Usage: qareen query \"<issue>\"")
			return
		}
		queryDaemon(strings.Join(os.Args[2:], " "))
	case "list":
		limit := 20
		if len(os.Args) >= 3 {
			if l, err := strconv.Atoi(os.Args[2]); err == nil {
				limit = l
			}
		}
		listEvents(limit)
	case "clear":
		clearEvents()
	case "dashboard":
		serveDashboard()
	default:
		printUsage()
	}
}

func printUsage() {
	fmt.Printf("%s%s================ QAREEN USER DIGITAL TWIN ================%s\n", Blue, Bold, Reset)
	fmt.Println("Usage:")
	fmt.Println("  qareen start          Start the background logging daemon & embedding server")
	fmt.Println("  qareen stop           Stop all Qareen background processes")
	fmt.Println("  qareen status         Show status of the daemon and database statistics")
	fmt.Println("  qareen doctor         Check service health and configuration")
	fmt.Println("  qareen token [role]   Print admin or ingest bearer token")
	fmt.Println("  qareen pause|resume   Pause or resume event collection")
	fmt.Println("  qareen query <issue>  Search history and get evidence-cited answers")
	fmt.Println("  qareen list [limit]   List the most recently logged events")
	fmt.Println("  qareen export         Export local events as JSON")
	fmt.Println("  qareen clear          Delete all logged events from the database")
	fmt.Println("  qareen dashboard      Serve the web dashboard at http://127.0.0.1:2847")
}

func getPaths() (string, string, string, string) {
	home, _ := os.UserHomeDir()
	dbPath := os.Getenv("QAREEN_DB_PATH")
	if dbPath == "" {
		dbPath = filepath.Join(home, ".qareen.db")
	}
	runtimeDir := os.Getenv("XDG_RUNTIME_DIR")
	if runtimeDir == "" {
		runtimeDir = qareenDataDir()
	}
	return dbPath, filepath.Join(runtimeDir, "qareend.pid"), filepath.Join(runtimeDir, "qareen_py.pid"), filepath.Join(qareenDataDir(), "collector.log")
}

func startDaemon()  { serviceControl("start") }
func stopDaemon()   { serviceControl("stop") }
func statusDaemon() { serviceControl("status") }

func runDaemonLoop() int {
	dbPath, daemonPidPath, _, _ := getPaths()
	lock, err := os.OpenFile(daemonPidPath+".lock", os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		logError("Collector lock unavailable")
		return 1
	}
	defer lock.Close()
	if syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB) != nil {
		logError("Collector already running")
		return 1
	}
	defer syscall.Flock(int(lock.Fd()), syscall.LOCK_UN)

	schemaLock, err := os.OpenFile(dbPath+".migration.lock", os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW, 0600)
	if err != nil {
		logError("Schema lock unavailable")
		return 1
	}
	defer schemaLock.Close()
	if err = syscall.Flock(int(schemaLock.Fd()), syscall.LOCK_EX); err != nil {
		return 1
	}

	db, err := sql.Open("sqlite", dbPath+"?_pragma=busy_timeout(10000)&_pragma=journal_mode(WAL)")
	if err != nil {
		logError("Failed to open SQLite database: %v", err)
		return 1
	}
	defer db.Close()

	_, err = db.Exec(`CREATE TABLE IF NOT EXISTS events (
		id INTEGER PRIMARY KEY AUTOINCREMENT,
		timestamp DATETIME DEFAULT CURRENT_TIMESTAMP,
		event_type TEXT,
		app TEXT,
		content TEXT,
		embedding BLOB
	)`)
	if err != nil {
		logError("Failed to initialize database tables: %v", err)
		return 1
	}
	if _, err = db.Exec(`CREATE INDEX IF NOT EXISTS idx_events_timestamp ON events(timestamp)`); err != nil {
		logError("Failed to create timestamp index: %v", err)
	}
	if err := ensureEventSchema(db); err != nil {
		logError("Schema initialization failed: %v", err)
		return 1
	}
	syscall.Flock(int(schemaLock.Fd()), syscall.LOCK_UN)
	os.Chmod(dbPath, 0600)
	logInfo("Daemon loop started (event bodies are not logged).")

	go drainOutbox()
	go collectJournal(db)
	if os.Getenv("QAREEN_CAPTURE_KEYBINDS") == "1" {
		go startKeybindTracker(db)
	}
	go startNotificationWatcher(db)
	go startFileWatcher(db)

	sigs := make(chan os.Signal, 1)
	signal.Notify(sigs, syscall.SIGINT, syscall.SIGTERM)
	done := make(chan bool, 1)
	go func() {
		<-sigs
		logInfo("Terminating daemon loop gracefully...")
		done <- true
	}()

	home, _ := os.UserHomeDir()
	var lastClass, lastTitle string
	var lastZshSize, lastBashSize int64
	zshPath := filepath.Join(home, ".zsh_history")
	bashPath := filepath.Join(home, ".bash_history")
	if fi, err := os.Stat(zshPath); err == nil {
		lastZshSize = fi.Size()
	}
	if fi, err := os.Stat(bashPath); err == nil {
		lastBashSize = fi.Size()
	}

	lastPlacesTimestamp := time.Now().UnixMicro()
	firefoxCursorPath := filepath.Join(qareenDataDir(), "firefox.cursor")
	if raw, err := os.ReadFile(firefoxCursorPath); err == nil {
		if v, err := strconv.ParseInt(strings.TrimSpace(string(raw)), 10, 64); err == nil {
			lastPlacesTimestamp = v
		}
	}

	var lastTabs []string
	tickerFast := time.NewTicker(2 * time.Second)
	tickerMedium := time.NewTicker(5 * time.Second)
	tickerSlow := time.NewTicker(30 * time.Second)
	defer tickerFast.Stop()
	defer tickerMedium.Stop()
	defer tickerSlow.Stop()

	for {
		select {
		case <-done:
			logInfo("Daemon loop exited.")
			return 0
		case <-tickerFast.C:
			c, t, err := getActiveWindow()
			if err == nil && (c != lastClass || t != lastTitle) && (c != "" || t != "") {
				if logEvent(db, "window", c, "Observed active window title: "+t) {
					lastClass = c
					lastTitle = t
				}
			}
		case <-tickerMedium.C:
			lastZshSize = scanShellHistory(db, zshPath, lastZshSize, true)
			lastBashSize = scanShellHistory(db, bashPath, lastBashSize, false)
			if profile, err := findFirefoxProfile(); err == nil {
				latest, ok := scanFirefoxHistory(filepath.Join(profile, "places.sqlite"), lastPlacesTimestamp, db)
				if ok && latest > lastPlacesTimestamp {
					lastPlacesTimestamp = latest
					atomicPrivateFile(firefoxCursorPath, []byte(strconv.FormatInt(latest, 10)))
				}
			}
		case <-tickerSlow.C:
			tabs, err := getFirefoxTabs()
			if err == nil {
				var currentTabStrings []string
				for _, tab := range tabs {
					currentTabStrings = append(currentTabStrings, fmt.Sprintf("%s (%s)", tab.Title, tab.URL))
				}
				for _, tabStr := range currentTabStrings {
					isNew := true
					for _, oldTab := range lastTabs {
						if tabStr == oldTab {
							isNew = false
							break
						}
					}
					if isNew {
						logEvent(db, "tab", "firefox", fmt.Sprintf("Observed browser tab: %s", tabStr))
					}
				}
				lastTabs = currentTabStrings
			}
		}
	}
}

func logEvent(db *sql.DB, eventType, app, content string) bool {
	return persistEvent(db, eventType, app, content, time.Now().UTC(), "")
}

func queryDaemon(queryText string) {
	var answer struct {
		Answer  string `json:"answer"`
		Results []struct {
			ID        int    `json:"id"`
			Content   string `json:"content"`
			Timestamp string `json:"timestamp"`
		} `json:"results"`
		Coverage interface{} `json:"coverage"`
	}
	if err := callAPI("POST", "/api/ask", map[string]interface{}{"query": queryText}, &answer); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Println(answer.Answer)
	for _, event := range answer.Results {
		fmt.Printf("[event:%d] %s %s\n", event.ID, event.Timestamp, event.Content)
	}
	fmt.Printf("Coverage: %v\n", answer.Coverage)
}

func listEvents(limit int) {
	dbPath, _, _, _ := getPaths()
	db, err := sql.Open("sqlite", dbPath+"?_pragma=busy_timeout(10000)&_pragma=journal_mode(WAL)")
	if err != nil {
		fmt.Printf("Error: %v\n", err)
		return
	}
	defer db.Close()

	rows, err := db.Query("SELECT id, timestamp, event_type, app, content FROM events ORDER BY id DESC LIMIT ?", limit)
	if err != nil {
		fmt.Printf("Error querying events: %v\n", err)
		return
	}
	defer rows.Close()

	fmt.Printf("%s%sRecent Logged Events (Last %d):%s\n", Blue, Bold, limit, Reset)
	for rows.Next() {
		var id int
		var timestamp, eventType, app, content string
		if err := rows.Scan(&id, &timestamp, &eventType, &app, &content); err == nil {
			fmt.Printf("  [%d] [%s] [%s] [%s] %s\n", id, timestamp, strings.ToUpper(eventType), app, content)
		}
	}
}

func clearEvents() {
	var result interface{}
	if err := callAPI("POST", "/api/delete", map[string]interface{}{"all": true}, &result); err != nil {
		fmt.Fprintln(os.Stderr, err)
		os.Exit(1)
	}
	fmt.Println("Cleared event memory, associated proposals and legacy derived copies.")
}

func logInfo(format string, args ...interface{}) {
	fmt.Printf("[INFO] [%s] %s\n", time.Now().Format("2006-01-02 15:04:05"), fmt.Sprintf(format, args...))
}

func logError(format string, args ...interface{}) {
	fmt.Fprintf(os.Stderr, "[ERROR] [%s] %s\n", time.Now().Format("2006-01-02 15:04:05"), fmt.Sprintf(format, args...))
}

func serveDashboard() {
	mux := http.NewServeMux()
	mux.HandleFunc("/api/", proxyAPI)
	sub, _ := fs.Sub(dashboardFS, "dashboard")
	mux.Handle("/", http.FileServer(http.FS(sub)))
	mux.Handle("/dashboard/", http.StripPrefix("/dashboard/", http.FileServer(http.FS(sub))))
	secure := http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Host != "127.0.0.1:2847" && r.Host != "localhost:2847" {
			http.Error(w, "Invalid host", 403)
			return
		}
		w.Header().Set("Content-Security-Policy", "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
		w.Header().Set("X-Content-Type-Options", "nosniff")
		w.Header().Set("Cache-Control", "no-store")
		mux.ServeHTTP(w, r)
	})
	fmt.Println("Dashboard: http://127.0.0.1:2847 (enter the token from qareen token admin)")
	server := &http.Server{
		Addr:              "127.0.0.1:2847",
		Handler:           secure,
		ReadHeaderTimeout: 5 * time.Second,
		ReadTimeout:       15 * time.Second,
		WriteTimeout:      90 * time.Second,
		IdleTimeout:       30 * time.Second,
	}
	if err := server.ListenAndServe(); err != nil {
		fmt.Fprintln(os.Stderr, err)
	}
}
