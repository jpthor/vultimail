//go:build vmfixture

package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"syscall"
	"unicode/utf16"
)

func recoveryDirectory(account string) (string, error) {
	base := os.Getenv("VULTIMAIL_AUTH_DIR")
	if !filepath.IsAbs(base) || account == "" || len(account) > 512 || os.Geteuid() == 0 {
		return "", os.ErrPermission
	}
	for _, part := range []string{"", "contact-recovery", fmt.Sprintf("%x", sha256.Sum256(legacyJSON(account)))} {
		if part != "" {
			base = filepath.Join(base, part)
			if err := os.Mkdir(base, 0700); err != nil && !os.IsExist(err) {
				return "", err
			}
		}
		info, err := os.Lstat(base)
		if err != nil || !info.IsDir() || info.Mode().Perm() != 0700 || int(info.Sys().(*syscall.Stat_t).Uid) != os.Geteuid() {
			return "", os.ErrPermission
		}
	}
	return base, nil
}

// Older owners stored signed, encrypted v1 arrays. Preserve the canonical JSON
// used by their directory and post-write hashes, including ASCII escapes.
func legacyJSON(value any) []byte {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if enc.Encode(value) != nil {
		return nil
	}
	var out bytes.Buffer
	for _, c := range utf16.Encode([]rune(string(bytes.TrimSuffix(buf.Bytes(), []byte("\n"))))) {
		if c >= 127 {
			fmt.Fprintf(&out, "\\u%04x", c)
		} else {
			out.WriteByte(byte(c))
		}
	}
	return out.Bytes()
}

func legacyCards(data string) []byte {
	var cards []struct {
		Data, Signature string
		Type            int
	}
	if json.Unmarshal([]byte(data), &cards) != nil || len(cards) < 1 || len(cards) > 2 {
		return nil
	}
	for i, c := range cards {
		if c.Type != 2+i || c.Data == "" || c.Signature == "" {
			return nil
		}
	}
	return []byte(fmt.Sprintf("%x", sha256.Sum256(legacyJSON(cards))))
}
