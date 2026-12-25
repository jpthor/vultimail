package fixture

import (
	"bytes"
	"compress/gzip"
	"compress/zlib"
	"crypto/tls"
	"io"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"sync"
	"testing"
	"time"
)

func TestExchange(t *testing.T) {
	tmp := t.TempDir()
	crt, key := filepath.Join(tmp, "cert.pem"), filepath.Join(tmp, "key.pem")
	cmd := exec.Command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=mail.proton.me", "-addext", "subjectAltName=DNS:mail.proton.me,DNS:app.simplelogin.io,DNS:family.example.invalid,DNS:storage.proton.me", "-keyout", key, "-out", crt)
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("%v %s", err, out)
	}
	cert, err := tls.LoadX509KeyPair(crt, key)
	if err != nil {
		t.Fatal(err)
	}
	var mu sync.Mutex
	var clients []string
	var mixed []string
	s := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.TLS == nil || r.TLS.ServerName != strings.Split(r.Host, ":")[0] || r.Close == (r.Host == "mail.proton.me" && r.Method == "GET" && strings.HasPrefix(r.URL.Path, "/api/")) {
			t.Error("bad TLS host or connection policy")
		}
		b, _ := io.ReadAll(r.Body)
		switch r.URL.Path {
		case "/object":
			if r.Host != "storage.proton.me" || r.Header.Get("Authorization") != "" || r.Header.Get("X-Pm-Uid") != "" || r.Header.Get("pm-storage-token") != "block" || r.RequestURI != "/object?x=1" {
				t.Error("storage credential isolation")
			}
			block := []byte{0, 1, 2, 255, 0}
			if r.Method == "POST" {
				r.Body = io.NopCloser(bytes.NewReader(b))
				f, h, err := r.FormFile("Block")
				if err != nil {
					t.Error(err)
					return
				}
				defer f.Close()
				raw, err := io.ReadAll(f)
				if err != nil || h.Filename != "blob" || !bytes.Equal(raw, block) {
					t.Error("block encoding")
				}
			}
			w.Write(block)
		case "/api/drive/v2/shares/S/members/M":
			if r.Host != "mail.proton.me" || r.Method != "DELETE" || r.Header.Get("Authorization") != "Bearer owner" || r.Header.Get("X-Pm-Uid") != "uid" || r.Header.Get("pm-storage-token") != "" {
				t.Error("owner token isolation")
			}
			w.Write([]byte{0, 1, 2, 255, 0})
		case "/api/auth/v4":
			if r.Method != "POST" || r.Header.Get("X-Pm-Human-Verification-Token") != "proof" ||
				r.Header.Get("X-Pm-Human-Verification-Token-Type") != "captcha" || string(b) != "{}" {
				t.Error("verification headers")
			}
			w.Write([]byte("{}"))
		case "/api/mail/compressed":
			w.Header().Set("Content-Encoding", "gzip")
			z := gzip.NewWriter(w)
			z.Write([]byte(strings.Repeat("z", 4096)))
			z.Close()
		case "/api/mail/mixed":
			mu.Lock()
			mixed = append(mixed, r.RemoteAddr)
			n := len(mixed)
			mu.Unlock()
			if n == 2 || n == 3 {
				time.Sleep(300 * time.Millisecond)
			}
			w.Write([]byte("ok"))
		case "/api/mail/reuse":
			mu.Lock()
			defer mu.Unlock()
			clients = append(clients, r.RemoteAddr)
			switch len(clients) {
			case 1:
				w.(http.Flusher).Flush()
			case 3:
				w.Header().Set("Connection", "close")
			}
			w.Write([]byte("ok"))
		case "/api/mail/test":
			if r.Method != "GET" || r.Header.Get("Authorization") != "Bearer fixture" || r.Header.Get("X-Pm-Uid") != "uid" {
				t.Error("mail credentials")
			}
			w.Header().Set("Retry-After", "12")
			w.Header().Set("Content-Encoding", "gzip")
			w.WriteHeader(429)
			w.(http.Flusher).Flush()
			z := gzip.NewWriter(w)
			z.Write([]byte("a\x00bcd"))
			z.Close()
		case "/api/alias/5":
			if r.Method != "PATCH" || r.Header.Get("Authentication") != "alias" || r.Header.Get("Authorization") != "" || string(b) != "{}" {
				t.Error("alias boundary")
			}
			w.WriteHeader(204)
		case "/api/mail/v4/attachments":
			if r.Method != "POST" || len(b) != 67 || !strings.HasPrefix(r.Header.Get("Content-Type"), "multipart/form-data; boundary=") {
				t.Error("multipart")
			}
			w.Header().Set("Content-Encoding", "deflate")
			z := zlib.NewWriter(w)
			z.Write([]byte("yes"))
			z.Close()
		case "/family/join":
			if r.Host != "family.example.invalid:8443" || r.Method != "POST" || string(b) != "signed-proof" || r.Header.Get("Authorization") != "" || r.Header.Get("Content-Type") != "application/octet-stream" {
				t.Error("family post scope")
			}
			w.Write([]byte("family-test"))
		case "/redirect":
			http.Redirect(w, r, "/unexpected", 302)
		case "/large":
			w.Header().Set("Content-Encoding", "gzip")
			z := gzip.NewWriter(w)
			z.Write(make([]byte, 4096))
			z.Close()
		case "/slow":
			time.Sleep(1200 * time.Millisecond)
		default:
			t.Errorf("unexpected request %q", r.URL.Path)
		}
	}))
	s.TLS = &tls.Config{Certificates: []tls.Certificate{cert}, MinVersion: tls.VersionTLS12}
	s.StartTLS()
	defer s.Close()
	_, port, _ := net.SplitHostPort(s.Listener.Addr().String())
	cmd = exec.Command(os.Getenv("VM_TEST_EXCHANGE"), port)
	cmd.Env = append(os.Environ(), "SSL_CERT_FILE="+crt, "HTTPS_PROXY=http://127.0.0.1:1")
	if out, err := cmd.CombinedOutput(); err != nil {
		t.Fatalf("%v %s", err, out)
	}
	mu.Lock()
	defer mu.Unlock()
	if len(mixed) != 6 || mixed[0] != mixed[1] || mixed[1] != mixed[2] || mixed[2] == mixed[3] || mixed[3] != mixed[4] || mixed[4] != mixed[5] {
		t.Fatal("expected exactly one rotation after two slow warm GETs, without replay", mixed)
	}
	if len(clients) != 4 || clients[0] != clients[1] || clients[1] != clients[2] || clients[2] == clients[3] {
		t.Fatal("expected reuse across chunked and sized replies, then reconnect after close", clients)
	}
}
