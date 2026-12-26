// A real stdio worker and a mock enrollment owner with loopback-only HTTPS.
package benchmark

import (
	"bufio"
	"crypto/tls"
	"encoding/json"
	"fmt"
	"net"
	"net/http"
	"net/http/httptest"
	"os"
	"os/exec"
	"path/filepath"
	"slices"
	"strings"
	"sync"
	"testing"
	"time"
)

func must(t *testing.T, err error) {
	t.Helper()
	if err != nil {
		t.Fatal(err)
	}
}

func TestMixedReads(t *testing.T) {
	root := os.Getenv("VM_BENCH_ROOT")
	if root == "" {
		t.Skip("use benchmarks/mcp-loopback.sh")
	}
	if !strings.HasPrefix(root, "/tmp/vm-mixed.") || filepath.Clean(root) != root || filepath.Base(root) != "proton" {
		t.Fatal("expected temporary benchmark copy")
	}
	cert, key := root+"/cert.pem", root+"/key.pem"
	must(t, exec.Command("openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1", "-subj", "/CN=mail.proton.me", "-addext", "subjectAltName=DNS:mail.proton.me", "-keyout", key, "-out", cert).Run())
	pair, err := tls.LoadX509KeyPair(cert, key)
	must(t, err)
	const addr = "fixture@example.invalid"
	routes := map[string]string{
		"/api/core/v4/users":     `{"User":{"ID":"fixture-owner"}}`,
		"/api/core/v4/addresses": `{"Addresses":[{"Email":"fixture@example.invalid","Status":1,"ID":"fixture-address"}]}`,
		"/api/calendar/v1":       `{"Calendars":[{"ID":"fixture-calendar"}]}`,
		"/api/contacts/v4/contacts/emails?PageSize=1&Page=0": `{"ContactEmails":[],"Total":0}`,
		"/api/core/v4/labels?Type=1":                         `{"Labels":[]}`,
		"/api/core/v4/labels?Type=3":                         `{"Labels":[]}`,
		"/api/mail/v4/messages/count":                        `{"Counts":[{"LabelID":"0","Total":6,"Unread":3}]}`,
	}
	var mu sync.Mutex
	var sockets map[string]int
	var scenario string
	server := httptest.NewUnstartedServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		row, ok := routes[r.RequestURI]
		if !ok || r.Method != "GET" || r.Host != "mail.proton.me" {
			t.Error("unexpected fixture request")
			w.WriteHeader(400)
			return
		}
		mu.Lock()
		sockets[r.RemoteAddr]++
		delay := 30 * time.Millisecond
		if len(sockets) == 1 {
			switch scenario {
			case "slow-first":
				delay = 300 * time.Millisecond
			case "slow-mid-session":
				// Start after enrollment, probes and five calendar reads.
				if sockets[r.RemoteAddr] > 9 {
					delay = 180 * time.Millisecond
				}
			}
		}
		mu.Unlock()
		time.Sleep(delay)
		fmt.Fprint(w, `{"Code":1000,`+row[1:])
	}))
	server.TLS = &tls.Config{Certificates: []tls.Certificate{pair}, MinVersion: tls.VersionTLS12}
	server.StartTLS()
	defer server.Close()
	_, port, err := net.SplitHostPort(server.Listener.Addr().String())
	must(t, err)
	exchange := root + "/vmhttp/exchange.blood"
	source, err := os.ReadFile(exchange)
	must(t, err)
	const dial = "let fd=dial(host,until,port)"
	if strings.Count(string(source), dial) != 1 {
		t.Fatal("loopback substitution failed")
	}
	code := strings.Replace(string(source), dial, `let fd=dial("127.0.0.1",until,`+port+")", 1)
	code = strings.ReplaceAll(code, "if std.os.target() is .Linux {\n        return Tls.roots", "if false {\n        return Tls.roots")
	must(t, os.WriteFile(exchange, []byte(code), 0600))
	build := exec.Command("bash", "-ec", "vmhttp/build.sh && bash transport/build.sh --mock")
	build.Dir = root
	if log, err := build.CombinedOutput(); err != nil {
		t.Fatalf("%v %s", err, log)
	}
	var steady time.Duration
	for _, mode := range []string{"steady", "slow-first", "slow-mid-session"} {
		degraded := mode != "steady"
		mu.Lock()
		scenario = mode
		sockets = map[string]int{}
		mu.Unlock()
		t.Run(mode, func(t *testing.T) {
			dir, err := os.MkdirTemp("/tmp", "vmmixed-")
			must(t, err)
			defer os.RemoveAll(dir)
			write := func(name, raw string) { must(t, os.WriteFile(filepath.Join(dir, name), []byte(raw), 0600)) }
			fp, token := strings.Repeat("A", 40), strings.Repeat("a", 64)
			write("policy.json", fmt.Sprintf(`{"fingerprint":"%s","token":"%s","user_id":"fixture-owner","address":"%s","mail":true,"blocked_senders":[],"grants":["content","folders"],"calendar_id":"fixture-calendar","worker_calendar":true,"calendar_write":true,"worker_event_edit":true,"worker_contacts":true,"contacts":true}`, fp, token, addr))
			write("config.json", fmt.Sprintf(`{"backend":"protonlite","protonlite":{"uid":%d,"token":"%s","services":["calendar","contacts"],"grants":["content","folders","event_edit"]}}`, os.Getuid(), token))
			write("protonlite-session."+fp+".gpg", `{"version":1,"uid":"fixture-uid","username":"fixture@example.invalid","access_token":"fixture-access","refresh_token":"fixture-refresh","salted_key_pass":"fixture-pass"}`)
			owner := exec.Command(root + "/build/vultimail-auth-mock")
			owner.Env = []string{"PATH=", "SSL_CERT_FILE=" + cert, "VULTIMAIL_AUTH_DIR=" + dir, "VULTIMAIL_MOCK_DIR=" + dir}
			must(t, owner.Start())
			defer func() { owner.Process.Kill(); owner.Wait() }()
			for i := 0; i < 600; i++ {
				if _, err := os.Stat(dir + "/socket"); err == nil {
					break
				}
				time.Sleep(10 * time.Millisecond)
			}
			worker := exec.Command(os.Getenv("VULTIMAIL_BLOOD_BIN"))
			worker.Env = []string{"PATH=", "CREDENTIALS_DIRECTORY=" + dir, "VULTIMAIL_TEST_SOCKET=" + dir + "/socket"}
			in, err := worker.StdinPipe()
			must(t, err)
			out, err := worker.StdoutPipe()
			must(t, err)
			must(t, worker.Start())
			defer func() { worker.Process.Kill(); worker.Wait() }()
			scan := bufio.NewScanner(out)
			scan.Buffer(make([]byte, 4096), 1048576)
			id := 0
			rpc := func(method, params string) string {
				id++
				_, err := fmt.Fprintf(in, `{"jsonrpc":"2.0","id":%d,"method":"%s","params":%s}`+"\n", id, method, params)
				must(t, err)
				if !scan.Scan() {
					t.Fatal("missing response", scan.Err())
				}
				var reply struct {
					ID     int
					Result *struct {
						IsError bool
						Content []struct{ Text string }
					}
				}
				must(t, json.Unmarshal(scan.Bytes(), &reply))
				if reply.ID != id || reply.Result == nil || reply.Result.IsError {
					t.Fatal("failed MCP call", id)
				}
				if method == "tools/call" {
					return reply.Result.Content[0].Text
				}
				return ""
			}
			rpc("initialize", `{"protocolVersion":"2025-06-18"}`)
			fmt.Fprintln(in, `{"jsonrpc":"2.0","method":"notifications/initialized"}`)
			rpc("tools/list", "{}")
			samples := map[string][]time.Duration{}
			for rep := 0; rep < 5; rep++ {
				start := time.Now()
				for i := 0; i < 11; i++ {
					name, args := "list_folders", "{}"
					if i == 0 {
						name, args = "capabilities", `{"check_services":true}`
					} else if i <= 5 {
						name = "list_calendars"
					}
					begin := time.Now()
					data := rpc("tools/call", fmt.Sprintf(`{"name":"%s","arguments":%s}`, name, args))
					if i == 0 && strings.Count(data, `"connected"`) < 2 {
						t.Fatal("missing service")
					}
					samples[name] = append(samples[name], time.Since(begin))
				}
				samples["session"] = append(samples["session"], time.Since(start))
			}
			mu.Lock()
			defer mu.Unlock()
			total := 0
			for _, count := range sockets {
				total += count
			}
			if total != 112 || (!degraded && len(sockets) != 1) || (degraded && len(sockets) != 2) {
				t.Fatal("unexpected request or socket count", total, len(sockets))
			}
			if mode == "slow-mid-session" {
				for _, count := range sockets {
					if count != 11 && count != 101 {
						t.Fatal("expected rotation after the two label reads", count)
					}
				}
			}
			for name, values := range samples {
				slices.Sort(values)
				t.Log(name, "median", values[len(values)/2])
				if name == "session" {
					if !degraded {
						steady = values[len(values)/2]
					} else if values[len(values)/2] > 2*steady {
						t.Error("warm session did not recover after socket rotation")
					}
				}
			}
		})
	}
}
