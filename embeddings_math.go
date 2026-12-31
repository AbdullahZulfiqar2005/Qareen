package main

import (
	"encoding/binary"
	"encoding/json"
	"math"
)

// encodeEmbedding packs a []float64 embedding into a compact little-endian
// float32 byte blob (4 bytes/dim instead of ~20 bytes/dim as JSON text).
func encodeEmbedding(embedding []float64) []byte {
	buf := make([]byte, 4*len(embedding))
	for i, v := range embedding {
		binary.LittleEndian.PutUint32(buf[i*4:], math.Float32bits(float32(v)))
	}
	return buf
}

// decodeEmbedding is the inverse of encodeEmbedding. It also transparently
// handles the legacy JSON-text format while preferring the known binary length.
func decodeEmbedding(raw []byte) ([]float64, bool) {
	// Known binary format wins over legacy sniffing: a float can begin with '['.
	if len(raw) != EmbedDim*4 {
		var legacy []float64
		if json.Unmarshal(raw, &legacy) == nil && len(legacy) > 0 {
			return legacy, true
		}
		return nil, false
	}
	result := make([]float64, EmbedDim)
	for i := range result {
		result[i] = float64(math.Float32frombits(binary.LittleEndian.Uint32(raw[i*4:])))
	}
	return result, true
}

func cosineSimilarity(a, b []float64) float64 {
	if len(a) != len(b) {
		return 0
	}
	var dotProduct, normA, normB float64
	for i := 0; i < len(a); i++ {
		dotProduct += a[i] * b[i]
		normA += a[i] * a[i]
		normB += b[i] * b[i]
	}
	if normA == 0.0 || normB == 0.0 {
		return 0.0
	}
	return dotProduct / (math.Sqrt(normA) * math.Sqrt(normB))
}
