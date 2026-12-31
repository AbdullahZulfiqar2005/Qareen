package main

import (
	"database/sql"
	"fmt"
	"path/filepath"
	"testing"
	"time"
)

func BenchmarkRedactContent(b *testing.B) {
	sample := "curl -H 'Authorization: Bearer gsk_supersecret123456789' https://api.example.com?token=abc123&password=hunter2"
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		_ = redactContent(sample)
	}
}

func BenchmarkDecodeEmbeddingBinary(b *testing.B) {
	vec := make([]float64, EmbedDim)
	for i := range vec {
		vec[i] = float64(i) * 0.001
	}
	raw := encodeEmbedding(vec)
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		if _, ok := decodeEmbedding(raw); !ok {
			b.Fatal("decode failed")
		}
	}
}

func BenchmarkCosineSimilarity384(b *testing.B) {
	a := make([]float64, EmbedDim)
	c := make([]float64, EmbedDim)
	for i := range a {
		a[i] = float64(i+1) * 0.01
		c[i] = float64(EmbedDim-i) * 0.01
	}
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		_ = cosineSimilarity(a, c)
	}
}

func BenchmarkPersistEventSQLite(b *testing.B) {
	dir := b.TempDir()
	db, err := sql.Open("sqlite", filepath.Join(dir, "bench.db")+"?_pragma=busy_timeout(10000)&_pragma=journal_mode(WAL)")
	if err != nil {
		b.Fatal(err)
	}
	defer db.Close()
	if _, err := db.Exec(`CREATE TABLE events(id INTEGER PRIMARY KEY AUTOINCREMENT, timestamp TEXT, event_type TEXT, app TEXT, content TEXT, embedding BLOB)`); err != nil {
		b.Fatal(err)
	}
	if err := ensureEventSchema(db); err != nil {
		b.Fatal(err)
	}
	now := time.Now().UTC()
	b.ResetTimer()
	for i := 0; i < b.N; i++ {
		persistEvent(db, "command", "zsh", "go test -race ./...", now, fmt.Sprintf("bench-%d", i))
	}
}
