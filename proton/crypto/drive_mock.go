//go:build vmfixture

package main

import (
	"crypto/sha256"
	"encoding/hex"
	"fmt"
	"os"
	"path/filepath"
)

// Digest-based exact route fixtures. No caller-controlled path components.
func driveTransfer(q driveWire, target string, data []byte) (int, []byte) {
	dir := os.Getenv("VULTIMAIL_MOCK_DIR")
	if dir == "" || (q.Storage == "" && (q.UID != "fixture-uid" || (q.Token != "fixture-access" && q.Token != "fixture-rotated"))) ||
		(q.Storage != "" && q.Token != "fixture-block") {
		return 0, nil
	}
	if q.Storage == "" {
		target = q.Route
	}
	key := fmt.Sprintf("drive-%x", sha256.Sum256([]byte(q.Method+" "+target)))
	path := filepath.Join(dir, key)
	if len(data) > 0 || q.Method == "DELETE" {
		f, err := os.OpenFile(path+".request", os.O_CREATE|os.O_EXCL|os.O_WRONLY, 0600)
		if err != nil {
			return 0, nil
		}
		_, err = f.Write(data)
		if f.Close() != nil || err != nil {
			return 0, nil
		}
	}
	payload := driveFixtureListing(dir, path)
	if payload == nil {
		return 0, nil
	}
	return 200, payload
}

// State transitions are optional fixture files, keyed entirely by two
// route digests. They simulate the next provider listing after a write.
func driveFixtureListing(dir, path string) []byte {
	trigger := readPrivate(path + ".after")
	if len(trigger) == 64 {
		if _, err := hex.DecodeString(string(trigger)); err == nil {
			if _, err := os.Lstat(filepath.Join(dir, "drive-"+string(trigger)+".request")); err == nil {
				return readPrivate(path + ".changed")
			}
		}
	}
	return readPrivate(path)
}
