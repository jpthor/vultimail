//go:build vmfixture

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

// Reproduce the old summary workflows through JSON-RPC, including a worker
// which advertises more permissions than the owner will actually allow.
func TestWorkerContract(t *testing.T) {
	worker := os.Getenv("VULTIMAIL_BLOOD_BIN")
	if worker == "" {
		t.Skip("native MCP worker required")
	}
	if !filepath.IsAbs(worker) {
		t.Fatal("absolute worker path required")
	}
	const address = "fixture@example.invalid"
	dir, write, _ := startDriveFixture(t, record{"grants": []string{"content"}, "folders": []string{"INBOX", "Archive"}, "worker_calendar": true, "calendar_id": "test-calendar", "worker_contacts": true, "contacts": true, "contact_grants": []string{"contact_details"}})
	token := strings.Repeat("a", 64)
	write("config.json", record{"backend": "protonlite", "protonlite": record{"uid": os.Geteuid(), "token": token, "services": []string{"contacts", "calendar"}, "grants": []string{"contact_details", "content", "event_edit", "empty_trash"}, "folders": []string{"INBOX", "Trash"}}})
	write("calendars.json", record{"Code": 1000, "Calendars": []record{{"ID": "test-calendar"}}})
	write("emails.json", record{"Code": 1000, "Total": 2, "ContactEmails": []record{{"Name": "Test Person", "Email": address, "ContactID": "test1"}, {"Name": "Other", "Email": "other@example.invalid", "ContactID": "test2"}}})
	write("index0.json", record{"Code": 1000, "Total": 1, "Contacts": []record{{"ID": "phone-only"}}})
	write("messages.json", record{"Code": 1000, "Total": 1, "Messages": []record{{"ID": "m1", "LabelIDs": []string{"0"}, "ConversationID": "conversation", "Subject": "Check mail", "Time": 123, "Sender": record{"Address": address}}}})
	event := record{"ID": "e1", "StartTime": 1798106400, "EndTime": 1798110000, "SharedEvents": []record{{"Type": 0, "Data": "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:demo\r\nDTSTART:20261224T100000Z\r\nDTEND:20261224T110000Z\r\nSUMMARY:Fixture meeting\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"}}}
	write("events.json", record{"Code": 1000, "Events": []record{event}})
	write("event.json", record{"Code": 1000, "Event": event})
	var req bytes.Buffer
	enc := json.NewEncoder(&req)
	id := 0
	send := func(method string, params record) {
		r := record{"jsonrpc": "2.0", "method": method, "params": params}
		if method != "notifications/initialized" {
			id++
			r["id"] = id
		}
		if err := enc.Encode(r); err != nil {
			t.Fatal(err)
		}
	}
	send("initialize", record{"protocolVersion": "2025-06-18"})
	send("notifications/initialized", record{})
	call := func(name string, args record) { send("tools/call", record{"name": name, "arguments": args}) }
	call("capabilities", record{"check_services": true})
	call("list_contacts", record{"limit": 1})
	call("search_contacts", record{"query": "person"})
	call("list_events", record{"start": "20261224T000000Z", "end": "20261225T000000Z"})
	call("search_mail_headers", record{"subject": "Check"})
	call("empty_trash", record{})
	call("list_contact_records", record{})
	write("bulk37.json", record{"Code": 2001, "Message": "private-error-sentinel"})
	if err := os.WriteFile(filepath.Join(dir, "bulk37.json.status"), []byte("429 45"), 0600); err != nil {
		t.Fatal(err)
	}
	call("list_contact_records", record{"page": 37, "export": true})
	write("counts.json", record{"Code": 1000, "Counts": []record{{"LabelID": "0", "Total": 7, "Unread": 4}, {"LabelID": "6", "Total": 999, "Unread": 25}}})
	call("list_folders", record{})
	call("search_mail_headers", record{"folder": "Archive"})
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	proc := exec.CommandContext(ctx, worker)
	proc.Env = []string{"CREDENTIALS_DIRECTORY=" + dir, "VULTIMAIL_TEST_SOCKET=" + dir + "/socket"}
	proc.Stdin = &req
	out := fixture[[]byte](t)(proc.Output())
	if bytes.Contains(out, []byte("private-error-sentinel")) || bytes.Contains(out, []byte(token)) || bytes.Contains(out, []byte("fixture-access")) || bytes.Contains(out, []byte("phone-only")) {
		t.Fatal("owner-only fields disclosed")
	}
	rows := bytes.Split(bytes.TrimSpace(out), []byte("\n"))
	if len(rows) != id {
		t.Fatal("incomplete responses", len(rows))
	}
	for n, expect := range [][]string{nil, {"connected"}, {"Test Person", "\"more\":true"}, {"Test Person", "\"more\":false"}, {"Fixture meeting"}, {"Check mail", "conversation_id"}, {"\"isError\":true"}, {"contact_id", "\"total\":1"}, {"retry after 45s"}, {"INBOX", "UNSEEN"}, {"\"isError\":true"}} {
		for _, needle := range expect {
			if !bytes.Contains(rows[n], []byte(needle)) {
				t.Fatal(n+1, needle, string(rows[n]))
			}
		}
	}
	if bytes.Contains(rows[9], []byte("Archive")) || bytes.Contains(rows[9], []byte("999")) {
		t.Fatal("owner-only folder disclosed")
	}
	if bytes.Contains(rows[4], []byte("event_id")) {
		t.Fatal("worker escalated past owner grant")
	}
}

// Exercise startup before the synthetic owner listens, including the cases
// where a fixture helper that waits for the socket would hide the exit status.
func TestOwnerBoundary(t *testing.T) {
	bin, worker := os.Getenv("VULTIMAIL_AUTH_MOCK_BIN"), os.Getenv("VULTIMAIL_BLOOD_BIN")
	if bin == "" || worker == "" {
		t.Skip("mock owner and native worker required")
	}
	if !filepath.IsAbs(bin) || filepath.Base(bin) != "vultimail-auth-mock" || !filepath.IsAbs(worker) {
		t.Fatal("invalid fixture binaries")
	}
	for _, name := range []string{"wrong-account", "open-policy", "refresh", "blocked", "denied"} {
		t.Run(name, func(t *testing.T) {
			dir := fixture[string](t)(os.MkdirTemp("/tmp", "vm-boundary-"))
			defer os.RemoveAll(dir)
			write := func(path string, r record) {
				t.Helper()
				if err := os.WriteFile(filepath.Join(dir, path), driveJSON(r), 0600); err != nil {
					t.Fatal(err)
				}
			}
			const address = "fixture@example.invalid"
			token, fp := strings.Repeat("a", 64), strings.Repeat("A", 40)
			blocked := []string{}
			if name == "blocked" {
				blocked = append(blocked, "@EXAMPLE.INVALID")
			}
			write("policy.json", record{"fingerprint": fp, "token": token, "user_id": "fixture-owner", "address": address, "mail": name != "denied", "contacts": true, "blocked_senders": blocked})
			uid := "fixture-owner"
			exit := 0
			if name == "wrong-account" {
				uid = "different"
				exit = 3
			}
			if name == "open-policy" {
				if err := os.Chmod(dir+"/policy.json", 0644); err != nil {
					t.Fatal(err)
				}
				exit = 2
			}
			write("users.json", record{"Code": 1000, "User": record{"ID": uid}})
			write("addresses.json", record{"Code": 1000, "Addresses": []record{{"ID": "fixture-address", "Email": address, "Status": 1}}})
			session := "protonlite-session." + fp + ".gpg"
			access := "fixture-access"
			if name == "refresh" {
				access = "expired-token"
			}
			write(session, record{"version": 1, "uid": "fixture-uid", "username": address, "access_token": access, "refresh_token": "fixture-refresh", "salted_key_pass": ""})
			write("refresh.json", record{"Code": 1000, "UID": "fixture-uid", "AccessToken": "fixture-rotated", "RefreshToken": "fixture-next"})
			write("config.json", record{"backend": "protonlite", "protonlite": record{"uid": os.Geteuid(), "token": token, "services": []string{}}})
			write("messages.json", record{"Code": 1000, "Total": 1, "Messages": []record{{"ID": "m1", "Sender": record{"Address": address}, "Time": 1735689600, "Subject": "Synthetic message", "Unread": 1, "LabelIDs": []string{"0"}}}})
			ctx, cancel := context.WithTimeout(context.Background(), 8*time.Second)
			defer cancel()
			owner := exec.CommandContext(ctx, bin)
			owner.Env = []string{"VULTIMAIL_AUTH_DIR=" + dir, "VULTIMAIL_MOCK_DIR=" + dir}
			if exit != 0 {
				out, err := owner.CombinedOutput()
				if err == nil || owner.ProcessState == nil || owner.ProcessState.ExitCode() != exit || len(out) != 0 {
					t.Fatalf("expected silent exit %d, got %v", exit, err)
				}
				if _, err := os.Lstat(dir + "/socket"); !os.IsNotExist(err) {
					t.Fatal("unexpected socket")
				}
				return
			}
			if err := owner.Start(); err != nil {
				t.Fatal(err)
			}
			defer func() { owner.Process.Kill(); owner.Wait() }()
			for i := 0; i < 500; i++ {
				if _, err := os.Stat(dir + "/socket"); err == nil {
					break
				}
				if i == 499 {
					t.Fatal("no fixture socket")
				}
				time.Sleep(5 * time.Millisecond)
			}
			proc := exec.CommandContext(ctx, worker)
			proc.Env = []string{"CREDENTIALS_DIRECTORY=" + dir, "VULTIMAIL_TEST_SOCKET=" + dir + "/socket"}
			proc.Stdin = strings.NewReader(`{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18"}}
{"jsonrpc":"2.0","method":"notifications/initialized"}
{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"list_unread_emails","arguments":{}}}
{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"search_emails","arguments":{"query":"Synthetic"}}}
`)
			var diagnostics bytes.Buffer
			proc.Stderr = &diagnostics
			out := fixture[[]byte](t)(proc.Output())
			for _, secret := range []string{token, "fixture-access", "expired-token", "fixture-rotated", "fixture-next", "fixture-refresh"} {
				if bytes.Contains(out, []byte(secret)) || bytes.Contains(diagnostics.Bytes(), []byte(secret)) {
					t.Fatal("secret in MCP output")
				}
			}
			lines := bytes.Split(bytes.TrimSpace(out), []byte("\n"))
			if len(lines) != 3 {
				t.Fatal("missing responses")
			}
			for i, line := range lines[1:] {
				var reply struct {
					ID     int
					Result struct {
						IsError           bool
						StructuredContent *struct{ Messages []struct{ Subject string } }
					}
				}
				if json.Unmarshal(line, &reply) != nil || reply.ID != i+2 {
					t.Fatal("bad response")
				}
				body := reply.Result.StructuredContent
				if name == "denied" {
					if !reply.Result.IsError || body != nil {
						t.Fatal("mail scope exceeded")
					}
				} else if reply.Result.IsError || body == nil || body.Messages == nil {
					t.Fatal("missing mail result")
				} else if name == "blocked" {
					if len(body.Messages) != 0 {
						t.Fatal("blocked domain leaked")
					}
				} else if len(body.Messages) != 1 || body.Messages[0].Subject != "Synthetic message" {
					t.Fatal("missing message after refresh")
				}
			}
			if name == "refresh" {
				raw := fixture[[]byte](t)(os.ReadFile(filepath.Join(dir, session)))
				var rotated record
				if json.Unmarshal(raw, &rotated) != nil || rotated["access_token"] != "fixture-rotated" || rotated["refresh_token"] != "fixture-next" {
					t.Fatal("missing rotation")
				}
			}
		})
	}
}
