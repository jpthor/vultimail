//go:build vmfixture

package main

import (
	"bufio"
	"context"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"io"
	"net"
	"net/http"
	"os"
	"os/exec"
	"path/filepath"
	"strconv"
	"strings"
	"testing"
	"time"
)

// TestCalendarOverride runs two local processes and feeds their encrypted
// mutation payloads back as provider records. Never inherit a real service
// environment or let the HTTP client follow redirects or proxy settings.
func TestCalendarOverride(t *testing.T) {
	mock, dav := os.Getenv("VULTIMAIL_AUTH_MOCK_BIN"), os.Getenv("VULTIDAV_BLOOD_BIN")
	if mock == "" && dav == "" {
		t.Skip("requires mock owner and Blood DAV binaries")
	}
	if os.Geteuid() == 0 || filepath.Base(mock) != "vultimail-auth-mock" {
		t.Fatal("requires unprivileged mock-linked owner")
	}
	for _, path := range []string{mock, dav} {
		info, err := os.Lstat(path)
		if !filepath.IsAbs(path) || err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0111 == 0 {
			t.Fatalf("invalid fixture executable %q", path)
		}
	}
	dir := fixture[string](t)(os.MkdirTemp("/tmp", "vm-override-"))
	t.Cleanup(func() { os.RemoveAll(dir) })
	save := func(name string, value record) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(dir, name+".json"), fixture[[]byte](t)(json.Marshal(value)), 0600); err != nil {
			t.Fatal(err)
		}
	}
	digest := func(raw string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(raw))) }
	const address = "fixture@example.invalid"
	token := strings.Repeat("a", 64)
	save("policy", record{"fingerprint": strings.Repeat("A", 40), "token": token, "user_id": "fixture-owner", "address": address,
		"calendar_id": "fixture-calendar", "calendar_write": true, "calendar_delete": true, "worker_calendar": true, "worker_event_edit": true, "contacts": true, "mail": true, "blocked_senders": []string{}})
	t.Setenv("VM_RECORD_FIXTURE", dir)
	TestRecordFixture(t)
	save("calendars", record{"Code": 1000, "Calendars": []record{{"ID": "fixture-calendar"}}})
	save("events", record{"Code": 1000, "Events": []record{}, "More": 0})
	save("event_sync", record{"Code": 1001, "Responses": []record{
		{"Response": record{"Code": 1000, "Event": record{"ID": "e1"}}},
		{"Response": record{"Code": 1000, "Event": record{"ID": "detached-one"}}},
	}})
	socket := filepath.Join(dir, "socket")
	auth := "Basic " + base64.StdEncoding.EncodeToString([]byte("vulti:"+rand.Text()+rand.Text()))
	save("config", record{"socket": socket, "uid": os.Getuid(), "token": token, "address": address,
		"account_identity": digest(`["account","fixture-owner"]`), "calendar_identity": digest(`["calendar","fixture-owner","fixture-calendar"]`),
		"start": "20261224T000000Z", "end": "20261225T000000Z", "devices": []record{{"authorization_sha256": digest(auth), "scope": "calendar-delete"}}})
	ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
	t.Cleanup(cancel)
	launch := func(path string, env ...string) io.ReadCloser {
		t.Helper()
		cmd := exec.CommandContext(ctx, path)
		cmd.Env = env
		out := fixture[io.ReadCloser](t)(cmd.StdoutPipe())
		if err := cmd.Start(); err != nil {
			t.Fatal(err)
		}
		t.Cleanup(func() { cmd.Process.Kill(); cmd.Wait() })
		return out
	}
	launch(mock, "VULTIMAIL_AUTH_DIR="+dir, "VULTIMAIL_MOCK_DIR="+dir, "VM_EVENT_CAPTURE=1")
	deadline := time.Now().Add(8 * time.Second)
	for {
		if info, err := os.Lstat(socket); err == nil && info.Mode()&os.ModeSocket != 0 {
			break
		}
		if time.Now().After(deadline) {
			t.Fatal("owner did not bind fixture socket")
		}
		time.Sleep(10 * time.Millisecond)
	}
	out := launch(dav, "VULTIDAV_CONFIG_DIR="+dir)
	line := fixture[string](t)(bufio.NewReader(out).ReadString('\n'))
	port := fixture[uint64](t)(strconv.ParseUint(strings.TrimSpace(line), 10, 16))
	url := fmt.Sprintf("http://127.0.0.1:%d/vulti/default/%s.ics", port, digest("e1"))
	client := &http.Client{Timeout: 8 * time.Second, Transport: &http.Transport{DisableCompression: true, DisableKeepAlives: true}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	request := func(body, tag string, want int) (string, string) {
		t.Helper()
		method := "GET"
		if body != "" {
			method = "PUT"
		}
		req := fixture[*http.Request](t)(http.NewRequestWithContext(ctx, method, url, strings.NewReader(body)))
		req.Header.Set("Authorization", auth)
		req.Header.Set("Depth", "1")
		if body != "" {
			req.Header.Set("Content-Type", "text/calendar")
			if tag == "*" {
				req.Header.Set("If-None-Match", tag)
			} else {
				req.Header.Set("If-Match", tag)
			}
		}
		resp := fixture[*http.Response](t)(client.Do(req))
		defer resp.Body.Close()
		data := fixture[[]byte](t)(io.ReadAll(resp.Body))
		if resp.StatusCode != want {
			t.Fatalf("%s status %d, expected %d", method, resp.StatusCode, want)
		}
		return string(data), resp.Header.Get("ETag")
	}
	file := filepath.Join(dir, "event_sync.request")
	expectedChanges := 2
	captured := func() []record {
		t.Helper()
		data := fixture[[]byte](t)(os.ReadFile(file))
		var batch struct {
			MemberID string
			Events   []record
		}
		if json.Unmarshal(data, &batch) != nil || batch.MemberID != "fixture-member" || len(batch.Events) != expectedChanges {
			t.Fatal("unexpected changes for the pinned member")
		}
		if strings.Contains(string(data), "New time") || strings.Contains(string(data), "New title") || strings.Contains(string(data), "Private meeting") {
			t.Fatal("event details leaked outside encrypted payload")
		}
		if err := os.Remove(file); err != nil {
			t.Fatal(err)
		}
		return batch.Events
	}
	noWrite := func() {
		t.Helper()
		if _, err := os.Stat(file); !os.IsNotExist(err) {
			t.Fatal("unexpected provider mutation")
		}
	}
	const master = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:e1\r\nDTSTAMP:20261224T090000Z\r\nDTSTART:20261224T100000Z\r\nDTEND:20261224T110000Z\r\nRRULE:FREQ=DAILY;COUNT=2\r\nSUMMARY:Private meeting\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
	const child = "BEGIN:VEVENT\r\nUID:e1\r\nRECURRENCE-ID:20261224T100000Z\r\nDTSTAMP:20261224T090000Z\r\nDTSTART:20261224T130000Z\r\nDTEND:20261224T140000Z\r\nSUMMARY:New time\r\nEND:VEVENT\r\n"
	series := func(part string) string { return strings.Replace(master, "END:VCALENDAR", part+"END:VCALENDAR", 1) }
	for _, bad := range []string{child + child, strings.Replace(child, "UID:e1", "UID:e2", 1),
		strings.Replace(child, "RECURRENCE-ID:", "RECURRENCE-ID;RANGE=THISANDFUTURE:", 1),
		strings.Replace(child, "20261224T100000Z", "20261224T100001Z", 1),
		strings.Replace(child, "SUMMARY:", "RRULE:FREQ=DAILY\r\nSUMMARY:", 1),
		strings.Replace(child, "SUMMARY:", "ATTENDEE:mailto:t@example.invalid\r\nSUMMARY:", 1)} {
		request(series(bad), "*", 400)
		noWrite()
	}
	request(series(child), "*", 201)
	created := captured()
	publish := func(change record, id string) record {
		t.Helper()
		event := change["Event"].(record)
		cards := event["SharedEventContent"].([]any)
		if len(cards) != 2 || cards[0].(record)["Type"] != float64(2) || cards[1].(record)["Type"] != float64(3) {
			t.Fatal("expected signed timing and encrypted details")
		}
		for _, card := range cards {
			if !strings.Contains(card.(record)["Signature"].(string), "BEGIN PGP SIGNATURE") {
				t.Fatal("missing signature")
			}
		}
		return record{"ID": id, "CalendarID": "fixture-calendar", "IsOrganizer": 1, "SharedEvents": cards, "SharedKeyPacket": event["SharedKeyPacket"]}
	}
	parent := publish(created[0], "e1")
	override := publish(created[1], "detached-one")
	override["RecurrenceID"] = 1798106400
	if !strings.Contains(override["SharedEvents"].([]any)[0].(record)["Data"].(string), "RECURRENCE-ID:20261224T100000Z") {
		t.Fatal("unsigned recurrence ID")
	}
	save("event", record{"Code": 1000, "Event": parent})
	save("detached_one", record{"Code": 1000, "Event": override})
	save("events", record{"Code": 1000, "More": 0, "Events": []record{{"ID": "detached-one", "RecurrenceID": 1798106400}, {"ID": "e1", "StartTime": 1798106400, "EndTime": 1798110000}}})
	value, tag := request("", "", 200)
	if strings.Count(value, "BEGIN:VEVENT") != 2 || !strings.Contains(value, "SUMMARY:New time") || tag == "" {
		t.Fatal("failed to join master and child")
	}
	// A typed master edit must not overwrite detached details, nor submit
	// the old child a second time simply because it was part of the read.
	bound := func(action string, fields record) record {
		t.Helper()
		conn := fixture[net.Conn](t)(net.DialTimeout("unix", socket, time.Second))
		defer conn.Close()
		conn.SetDeadline(time.Now().Add(6 * time.Second))
		fields = record{"action": action, "identity": digest(`["calendar","fixture-owner","fixture-calendar"]`), "fields": fields}
		if err := json.NewEncoder(conn).Encode([]any{token, "bound_calendar", fields}); err != nil {
			t.Fatal(err)
		}
		var answer record
		if err := json.NewDecoder(conn).Decode(&answer); err != nil {
			t.Fatal(err)
		}
		return answer
	}
	page := bound("calendar", record{"calendar": "default", "start": "20261224T000000Z", "end": "20261225T000000Z", "limit": 10, "offset": 0})
	handle := page["items"].([]any)[0].(record)["event_id"]
	expectedChanges = 1
	save("event_sync", record{"Code": 1001, "Responses": []record{{"Response": record{"Code": 1000, "Event": record{"ID": "e1"}}}}})
	change := bound("update_event", record{"event_id": handle, "snapshot": digest(value), "title": "New title", "description": "master only"})
	if change["event_id"] != handle || captured()[0]["ID"] != "e1" {
		t.Fatal("typed master edit failed")
	}
	expectedChanges = 2
	save("event_sync", record{"Code": 1001, "Responses": []record{{"Response": record{"Code": 1000, "Event": record{"ID": "e1"}}}, {"Response": record{"Code": 1000, "Event": record{"ID": "detached-one"}}}}})
	edit := strings.Replace(value, "New time", "New title", 1)
	request(edit, tag, 204)
	updated := captured()
	if updated[1]["ID"] != "detached-one" {
		t.Fatal("updated wrong event")
	}
	// Change only the child to check that the aggregate ETag covers it.
	override["SharedEvents"] = updated[1]["Event"].(record)["SharedEventContent"]
	save("detached_one", record{"Code": 1000, "Event": override})
	request(edit, tag, 412)
	noWrite()
	latest, next := request("", "", 200)
	if !strings.Contains(latest, "SUMMARY:New title") || next == tag {
		t.Fatal("missing updated child")
	}
	request(master, next, 204)
	restored := captured()
	if restored[1]["ID"] != "detached-one" || restored[1]["DeletionReason"] != float64(0) || len(restored[1]) != 2 {
		t.Fatal("expected deletion of detached child only")
	}
	// A separate all-day series preserves DATE values, exclusive DTEND and
	// exclusions across a title edit. Moving it or converting it is refused.
	expectedChanges = 1
	save("events", record{"Code": 1000, "Events": []record{}, "More": 0})
	save("event_sync", record{"Code": 1001, "Responses": []record{{"Response": record{"Code": 1000, "Event": record{"ID": "e1"}}}}})
	const day = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:e1\r\nDTSTAMP:20261224T090000Z\r\nDTSTART;VALUE=DATE:20261224\r\nDTEND;VALUE=DATE:20261225\r\nRRULE:FREQ=DAILY;COUNT=2\r\nEXDATE;VALUE=DATE:20261225\r\nSUMMARY:Private meeting\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
	request(day, "*", 201)
	dayEvent := publish(captured()[0], "e1")
	save("event", record{"Code": 1000, "Event": dayEvent})
	save("events", record{"Code": 1000, "More": 0, "Events": []record{{"ID": "e1", "StartTime": 1798070400, "EndTime": 1798156800, "FullDay": 1}}})
	dayBody, dayTag := request("", "", 200)
	if !strings.Contains(dayBody, "DTEND;VALUE=DATE:20261225") || !strings.Contains(dayBody, "EXDATE;VALUE=DATE:20261225") {
		t.Fatal("lost DATE values")
	}
	request(master, dayTag, 409)
	request(strings.Replace(dayBody, "DTEND;VALUE=DATE:20261225", "DTEND;VALUE=DATE:20261226", 1), dayTag, 409)
	noWrite()
	page = bound("calendar", record{"calendar": "default", "start": "20261224T000000Z", "end": "20261225T000000Z", "limit": 10, "offset": 0})
	handle = page["items"].([]any)[0].(record)["event_id"]
	if bound("update_event", record{"event_id": handle, "snapshot": digest(dayBody), "description": "Only the details"})["event_id"] != handle || captured()[0]["ID"] != "e1" {
		t.Fatal("typed all-day description edit failed")
	}
	request(strings.Replace(dayBody, "Private meeting", "New title", 1), dayTag, 204)
	if captured()[0]["ID"] != "e1" {
		t.Fatal("updated wrong all-day record")
	}
}
