//go:build !vmfixture

package main

import (
	"bytes"
	"crypto/tls"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os/exec"
	"path/filepath"
	"testing"
)

func TestDriveTLSFixture(t *testing.T) {
	dir := t.TempDir()
	crt, key := filepath.Join(dir, "cert.pem"), filepath.Join(dir, "key.pem")
	cmd := exec.Command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=mail.proton.me", "-addext", "subjectAltName=DNS:mail.proton.me,DNS:storage.proton.me", "-keyout", key, "-out", crt)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("%v %s", err, out)
	}
	cert, err := tls.LoadX509KeyPair(crt, key)
	if err != nil {
		t.Fatal(err)
	}
	block := []byte{0, 1, 2, 255, 0}
	s := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.Host == "storage.proton.me" {
			if r.Header.Get("Authorization") != "" || r.Header.Get("X-Pm-Uid") != "" || r.Header.Get("pm-storage-token") != "block" || r.RequestURI != "/object?x=1" {
				t.Error("storage credential isolation")
			}
			if r.Method == "POST" {
				f, h, err := r.FormFile("Block")
				if err != nil {
					t.Error(err)
					return
				}
				defer f.Close()
				b, err := io.ReadAll(f)
				if err != nil || h.Filename != "blob" || !bytes.Equal(b, block) {
					t.Error("block encoding")
				}
			}
		} else if r.Host != "mail.proton.me" || r.Method != "DELETE" || r.Header.Get("Authorization") != "Bearer owner" || r.Header.Get("X-Pm-Uid") != "uid" || r.Header.Get("pm-storage-token") != "" {
			t.Error("owner token isolation")
		}
		w.Write(block)
	}))
	s.TLS = &tls.Config{Certificates: []tls.Certificate{cert}, MinVersion: tls.VersionTLS12}
	s.StartTLS()
	defer s.Close()
	_, port, _ := net.SplitHostPort(s.Listener.Addr().String())
	t.Setenv("SSL_CERT_FILE", crt)
	t.Setenv("VM_FIXTURE_PORT", port)
	const object = "https://storage.proton.me/object?x=1"
	for _, method := range []string{"POST", "GET", "DELETE"} {
		target := object
		q := driveWire{Method: method, Storage: object, Token: "block"}
		var body []byte
		if method == "POST" {
			body = block
		}
		if method == "DELETE" {
			q = driveWire{Method: method, Token: "owner", UID: "uid"}
			target = "https://mail.proton.me/api/drive/test"
		}
		status, got := driveTransfer(q, target, body)
		if status != 200 || !bytes.Equal(got, block) || cap(got) > 1024 {
			t.Fatalf("%s transfer failed (%d)", method, status)
		}
	}
}
