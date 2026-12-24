//go:build vmfixture

package main

import (
	"bufio"
	"crypto/ed25519"
	"crypto/rand"
	"crypto/sha256"
	"fmt"
	"io"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

func TestDAVFamily(t *testing.T) {
	bin := os.Getenv("VULTIMAIL_AUTH_MOCK_BIN")
	if bin == "" {
		t.Skip("requires isolated mock-linked receiver")
	}
	if !filepath.IsAbs(bin) || filepath.Base(bin) != "vultimail-auth-mock" {
		t.Fatal("fixture binary required")
	}
	dir := t.TempDir()
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	const origin = "https://family.example.invalid"
	const sender = "owner@example.invalid"
	pub, key, err := ed25519.GenerateKey(rand.Reader)
	if err != nil {
		t.Fatal(err)
	}
	cfg := record{"origin": origin, "sender": sender, "public_key": fmt.Sprintf("%x", pub), "port": 0, "accounts": record{"known": "prior@example.invalid"}}
	if err := os.WriteFile(filepath.Join(dir, "family.json"), driveJSON(cfg), 0600); err != nil {
		t.Fatal(err)
	}
	start := func() string {
		cmd := exec.Command(bin, "--family-join")
		cmd.Env = []string{"VULTIDAV_FAMILY_DIR=" + dir}
		out := fixture[io.ReadCloser](t)(cmd.StdoutPipe())
		if err := cmd.Start(); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { cmd.Process.Kill(); cmd.Wait() })
		line := fixture[string](t)(bufio.NewReader(out).ReadString('\n'))
		port := fixture[uint64](t)(strconv.ParseUint(strings.TrimSpace(line), 10, 16))
		return fmt.Sprintf("http://127.0.0.1:%d/family/join", port)
	}
	url := start()
	now := time.Now().Unix()
	sign := func(host, from, address string, stamp int64) string {
		data := driveJSON([]any{"vultidav-join-v1", host, from, address, stamp})
		return fmt.Sprintf("%x.%x", data, ed25519.Sign(key, data))
	}
	client := http.Client{Timeout: 3 * time.Second, Transport: &http.Transport{DisableKeepAlives: true}}
	call := func(proof string) string {
		t.Helper()
		r := fixture[*http.Response](t)(client.Post(url, "application/octet-stream", strings.NewReader(proof)))
		defer r.Body.Close()
		data := fixture[[]byte](t)(io.ReadAll(r.Body))
		if r.StatusCode == 403 && len(data) == 0 {
			return ""
		}
		if r.StatusCode != 200 || len(data) == 0 || r.Header.Get("Cache-Control") != "no-store" {
			t.Fatal("unexpected registration response", r.StatusCode)
		}
		return string(data)
	}
	const recipient = "family@example.invalid"
	proof := sign(origin, sender, recipient, now)
	for _, bad := range []string{"abcd", proof + "00", sign(origin, "wrong@example.invalid", recipient, now), sign(origin, sender, recipient, now-86400), sign(origin, sender, recipient, now+3600), sign("https://wrong.invalid", sender, recipient, now)} {
		if call(bad) != "" {
			t.Fatal("malformed, untrusted or expired registration accepted")
		}
	}
	if call(sign(origin, sender, "prior@example.invalid", now)) != "known" {
		t.Fatal("static membership changed")
	}
	expected := fmt.Sprintf("family-%x", sha256.Sum256([]byte(recipient)))[:23]
	if call(proof) != expected || call(sign(origin, sender, strings.ToUpper(recipient), now)) != expected {
		t.Fatal("unstable pending label")
	}
	url = start()
	if call(proof) != expected {
		t.Fatal("membership missing after reopen")
	}
	for i := 0; i < 14; i++ {
		if call(sign(origin, sender, fmt.Sprintf("user-%d@example.invalid", i), now)) == "" {
			t.Fatal("early capacity refusal", i)
		}
	}
	if call(sign(origin, sender, "overflow@example.invalid", now)) != "" || call(proof) != expected {
		t.Fatal("membership cap")
	}
	if _, err := os.Lstat(filepath.Join(dir, expected)); !os.IsNotExist(err) {
		t.Fatal("pending account activated")
	}
}
