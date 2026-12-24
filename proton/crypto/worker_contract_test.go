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
	dir, write, _ := startDriveFixture(t, record{"grants": []string{"content"}, "worker_calendar": true, "calendar_id": "test-calendar", "worker_contacts": true, "contacts": true, "contact_grants": []string{"contact_details"}})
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
	for n, expect := range [][]string{nil, {"connected"}, {"Test Person", "\"more\":true"}, {"Test Person", "\"more\":false"}, {"Fixture meeting"}, {"Check mail", "conversation_id"}, {"\"isError\":true"}, {"contact_id", "\"total\":1"}, {"retry after 45s"}} {
		for _, needle := range expect {
			if !bytes.Contains(rows[n], []byte(needle)) {
				t.Fatal(n+1, needle, string(rows[n]))
			}
		}
	}
	if bytes.Contains(rows[4], []byte("event_id")) {
		t.Fatal("worker escalated past owner grant")
	}
}
