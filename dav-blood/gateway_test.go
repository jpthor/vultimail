// Standalone offline integration. Run go test dav-blood/gateway_test.go with VULTIDAV_BLOOD_BIN set.
package gateway

import (
	"bufio"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base32"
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
	"sync/atomic"
	"testing"
	"time"
)

func TestPinnedGateway(t *testing.T) {
	bin := os.Getenv("VULTIDAV_BLOOD_BIN")
	if bin == "" {
		t.Skip("set VULTIDAV_BLOOD_BIN")
	}
	if !filepath.IsAbs(bin) || os.Geteuid() == 0 {
		t.Fatal("requires absolute binary and unprivileged account")
	}
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	dir, err := os.MkdirTemp("/tmp", "dav-check-")
	must(err)
	defer os.RemoveAll(dir)
	digest := func(s string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(s))) }
	auth := "Basic " + base64.StdEncoding.EncodeToString([]byte("guest:"+rand.Text()+rand.Text()))
	const alias = "calendar-2"
	account, base, other := digest("owner"), digest("base"), digest("other")
	key := digest("fixture")
	path := filepath.Join(dir, "socket")
	const card = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:person\r\nFN:Fixture Contact\r\nEND:VCARD\r\n"
	const event = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:sample\r\nDTSTART:20261224T100000Z\r\nDTEND:20261224T110000Z\r\nSUMMARY:Meeting\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
	type row = map[string]any
	grant := row{"authorization_sha256": digest(auth), "scope": "all", "calendar_identities": []string{other}}
	config := row{"uid": os.Geteuid(), "socket": path, "address": "mock@example.invalid", "token": key, "account_identity": account, "calendar_identity": base,
		"start": "20261224T000000Z", "end": "20261225T000000Z", "devices": []row{grant},
		"calendars": []row{{"alias": alias, "identity": other, "title": "Work & travel", "color": "123456"}}}
	save := func() {
		b, e := json.Marshal(config)
		must(e)
		must(os.WriteFile(filepath.Join(dir, "config.json"), b, 0600))
	}
	save()
	server, err := net.Listen("unix", path)
	must(err)
	var deleted, conflict, bulk, block, throttle atomic.Bool
	entered, release := make(chan struct{}), make(chan struct{})
	bulkEntered, bulkRelease := make(chan struct{}), make(chan struct{})
	var pauseBulk atomic.Bool
	var calls atomic.Int32
	answers := make(chan func(any, row) row, 2)
	done := make(chan struct{})
	defer func() { server.Close(); <-done }()
	go func() {
		defer close(done)
		for {
			conn, e := server.Accept()
			if e != nil {
				return
			}
			go func(conn net.Conn) {
				defer conn.Close()
				conn.SetDeadline(time.Now().Add(2 * time.Second))
				calls.Add(1)
				var frame []any
				if json.NewDecoder(conn).Decode(&frame) != nil || len(frame) != 3 || frame[0] != key {
					t.Error("unexpected fixture request")
					return
				}
				a, ok := frame[2].(row)
				if !ok {
					t.Error("missing parameters")
					return
				}
				select {
				case reply := <-answers:
					json.NewEncoder(conn).Encode(reply(frame[1], a))
					return
				default:
				}
				resp := row{"account_identity": account}
				switch frame[1] {
				case "check_contact_account":
					resp["matches"] = a["address"] == "mock@example.invalid"
				case "contact_snapshot":
					if throttle.Load() {
						resp = row{"contact_error": "APIError", "http": 429, "retry_after": 53}
						break
					}
					resp["cards"] = []string{card}
					if conflict.Load() {
						resp["cards"] = []string{strings.Replace(card, "Fixture Contact", "Alternative", 1), card}
					}
					if deleted.Load() {
						resp["cards"] = []string{}
					}
					if bulk.Load() {
						cards := make([]string, 2969)
						for i := range cards {
							cards[i] = strings.Replace(card, "UID:person", fmt.Sprintf("UID:person-%d", i), 1)
						}
						resp["cards"] = cards
						if pauseBulk.CompareAndSwap(true, false) {
							close(bulkEntered)
							select {
							case <-bulkRelease:
							case <-time.After(3 * time.Second):
								t.Error("phone discovery stalled behind bulk export")
								return
							}
						}
					}
				case "list_calendars":
					resp["identities"] = row{"default": base, alias: other}
				case "bound_calendar":
					if a["identity"] != other {
						t.Error("unapproved calendar identity")
						return
					}
					fields := a["fields"].(row)
					switch a["action"] {
					case "calendar":
						if block.CompareAndSwap(true, false) {
							close(entered)
							select {
							case <-release:
							case <-time.After(3 * time.Second):
								t.Error("slow calendar blocked unrelated requests")
								return
							}
						}
						if fields["calendar"] != alias {
							t.Error("wrong alias")
							return
						}
						resp["items"] = []row{{"event_id": "e"}}
						resp["more"] = false
					case "read_event":
						resp["path"] = "e"
						resp["content"] = event
						resp["etag"] = digest(event)
					default:
						t.Error("unexpected action")
						return
					}
				default:
					t.Error("unexpected operation")
					return
				}
				json.NewEncoder(conn).Encode(resp)
			}(conn)
		}
	}()
	var cmd *exec.Cmd
	manage := func(success bool, args ...string) string {
		t.Helper()
		tool := exec.Command(bin, args...)
		tool.Env = []string{"VULTIDAV_CONFIG_DIR=" + dir}
		out, e := tool.CombinedOutput()
		if success != (e == nil) || strings.Contains(string(out), key) || strings.Contains(string(out), account) || strings.Contains(string(out), digest(auth)) {
			t.Fatal("unexpected management outcome", args)
		}
		return string(out)
	}
	candidate := filepath.Join(dir, "candidate.json")
	configPath := filepath.Join(dir, "config.json")
	config["devices"] = []row{}
	save()
	must(os.Rename(configPath, candidate))
	manage(true, "enroll")
	manage(false, "enroll")
	manage(true, "check")
	if !strings.Contains(manage(true, "--status"), `"running":false`) {
		t.Fatal("inactive gateway reported running")
	}
	if calls.Swap(0) != 2 {
		t.Fatal("unexpected owner operations during enrollment")
	}
	config["devices"] = []row{grant}
	save()
	stop := func() {
		if cmd != nil {
			cmd.Process.Kill()
			cmd.Wait()
			cmd = nil
		}
	}
	defer stop()
	origin := ""
	launch := func() {
		cmd = exec.Command(bin, "serve")
		cmd.Env = []string{"VULTIDAV_CONFIG_DIR=" + dir}
		out, e := cmd.StdoutPipe()
		must(e)
		must(cmd.Start())
		line, e := bufio.NewReader(out).ReadString('\n')
		must(e)
		port, e := strconv.ParseUint(strings.TrimSpace(line), 10, 16)
		must(e)
		origin = fmt.Sprintf("http://127.0.0.1:%d", port)
	}
	launch()
	client := &http.Client{Timeout: 5 * time.Second, Transport: &http.Transport{Proxy: nil}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	call := func(method, path, body string, status int) string {
		t.Helper()
		req, e := http.NewRequest(method, origin+path, strings.NewReader(body))
		must(e)
		req.Header.Set("Authorization", auth)
		req.Header.Set("Depth", "1")
		resp, e := client.Do(req)
		must(e)
		defer resp.Body.Close()
		got, e := io.ReadAll(resp.Body)
		must(e)
		if resp.StatusCode != status {
			t.Fatalf("%s %s got %d want %d", method, path, resp.StatusCode, status)
		}
		return string(got)
	}
	options := func(calendar bool) {
		t.Helper()
		req, e := http.NewRequest("OPTIONS", origin+"/", nil)
		must(e)
		req.Header.Set("Authorization", auth)
		resp, e := client.Do(req)
		must(e)
		defer resp.Body.Close()
		dav := resp.Header.Get("DAV")
		if resp.StatusCode != 200 || !strings.Contains(dav, "addressbook") || strings.Contains(dav, "calendar-access") != calendar || strings.Contains(resp.Header.Get("Allow"), "PUT") {
			t.Fatal("incorrect OPTIONS discovery", resp.Header)
		}
	}
	options(true)
	call("OPTIONS", "/vulti/contacts/", "", 200)
	call("OPTIONS", "/vulti/calendar-2/", "", 200)
	meta := call("PROPFIND", "/vulti/", "", 207)
	if strings.Contains(meta, "/vulti/default/") || !strings.Contains(meta, "Work &amp; travel") || !strings.Contains(meta, "#123456FF") {
		t.Fatal("incorrect scoped discovery")
	}
	call("PROPFIND", "/vulti/default/", "", 403)
	if calls.Load() != 0 {
		t.Fatal("unauthorized collection reached owner")
	}
	if call("GET", "/vulti/calendar-2/"+digest("sample")+".ics", "", 200) != event {
		t.Fatal("incorrect named calendar")
	}
	sync := func(collection, token string, want int) string {
		return call("REPORT", "/vulti/"+collection+"/", `<sync-collection xmlns="DAV:"><sync-token>`+token+`</sync-token><sync-level>1</sync-level><prop><getetag/></prop></sync-collection>`, want)
	}
	// Reuse is conditional on the owner confirming the exact request. Check
	// owner round trips directly so a stale local reply cannot pass on timing.
	const collection = "/vulti/contacts/"
	const query = `<C:addressbook-query xmlns:C="urn:ietf:params:xml:ns:carddav" xmlns:D="DAV:"><D:prop><D:getetag/><C:address-data/></D:prop><C:filter/></C:addressbook-query>`
	grant["scope"] = "contacts-delete"
	delete(grant, "calendar_identities")
	save()
	lease := digest("test report")
	complete := row{"account_identity": account, "cards": []string{card}, "report_lease": lease}
	confirmed := row{"account_identity": account, "unchanged": true, "report_lease": lease}
	expectSnapshot := func(wantLease bool, reply row) {
		answers <- func(op any, args row) row {
			got, present := args["report_lease"]
			if op != "contact_snapshot" || args["account_identity"] != account || present != wantLease || present && got != lease {
				t.Error("wrong report lease or account")
			}
			return reply
		}
	}
	report := func(body string, wantLease bool, reply row, status int) string {
		t.Helper()
		before := calls.Load()
		expectSnapshot(wantLease, reply)
		got := call("REPORT", collection, body, status)
		if calls.Load() != before+1 || len(answers) != 0 || strings.Contains(got, lease) || status != 207 && strings.Contains(got, "Fixture Contact") {
			t.Fatal("report skipped owner validation, retried or disclosed private data")
		}
		return got
	}
	ledger := filepath.Join(dir, "sync-"+digest(`["`+account+`","/vulti/contacts/",""]`)+".json")
	first := report(query, false, complete, 207)
	if !strings.Contains(first, "Fixture Contact") || report(query, true, confirmed, 207) != first {
		t.Fatal("warm report differs from cold inventory")
	}
	// An unchanged collection can retain a valid checkpoint whose exact
	// bytes differ from a fresh encoding (e.g. a different source order).
	original, err := os.ReadFile(ledger)
	must(err)
	must(os.WriteFile(ledger, append(original, '\n'), 0600))
	report(query, true, complete, 207)
	if report(query, true, confirmed, 207) != first {
		t.Fatal("valid unchanged checkpoint was rejected")
	}
	// Owners may withdraw the lease by returning fresh data instead of an
	// acknowledgment. A legacy snapshot with no lease cannot be reused.
	changed := strings.Replace(card, "Fixture Contact", "New Contact", 1)
	replacement := report(query, true, row{"account_identity": account, "cards": []string{changed}}, 207)
	if !strings.Contains(replacement, "New Contact") || strings.Contains(replacement, "Fixture Contact") {
		t.Fatal("discarded a new owner snapshot")
	}
	report(query, false, complete, 207)
	if strings.Contains(report(strings.Replace(query, "<C:address-data/>", "", 1), false, complete, 207), "Fixture Contact") {
		t.Fatal("report reused a different projection")
	}
	report(query, false, complete, 207)
	report(query, true, row{"contact_error": "APIError", "http": 429, "retry_after": 53}, 429)
	report(query, false, complete, 207)
	report(query, true, row{"account_identity": other, "unchanged": true, "report_lease": lease}, 503)
	report(query, false, complete, 207)
	report(query, true, row{"account_identity": account, "unchanged": true, "report_lease": digest("different")}, 503)
	report(query, false, complete, 207)

	// A write always scans afresh. Do not carry a previously confirmed card
	// through a successful deletion or back into an empty owner snapshot.
	expectSnapshot(false, complete)
	answers <- func(op any, args row) row {
		if op != "write_contact" || args["uid"] != "person" || args["expected"] != digest(card) || args["content"] != "" {
			t.Error("wrong delete intent")
		}
		return row{"accepted": true}
	}
	del, err := http.NewRequest("DELETE", origin+collection+digest("person")+".vcf", nil)
	must(err)
	del.Header.Set("Authorization", auth)
	del.Header.Set("If-Match", `"`+digest(card)+`"`)
	delResp, err := client.Do(del)
	must(err)
	delResp.Body.Close()
	if delResp.StatusCode != 204 || len(answers) != 0 {
		t.Fatal("delete against warm report failed", delResp.StatusCode)
	}
	if strings.Contains(report(query, false, row{"account_identity": account, "cards": []string{}}, 207), "Fixture Contact") {
		t.Fatal("deleted card returned from warm report")
	}

	// Both the checkpoint and the device must still be valid when a delayed
	// owner acknowledgment arrives. Reject concurrent scans of this collection.
	duringValidation := func(change func(), status int) {
		t.Helper()
		report(query, false, complete, 207)
		checking, resume := make(chan struct{}), make(chan struct{})
		answers <- func(op any, args row) row {
			if op != "contact_snapshot" || args["report_lease"] != lease {
				t.Error("expected a warm query")
			}
			close(checking)
			select {
			case <-resume:
			case <-time.After(3 * time.Second):
				t.Error("warm report blocked invalidation")
			}
			return confirmed
		}
		warm, err := http.NewRequest("REPORT", origin+collection, strings.NewReader(query))
		must(err)
		warm.Header.Set("Authorization", auth)
		warm.Header.Set("Depth", "1")
		revoked := make(chan bool, 1)
		go func() {
			r, e := client.Do(warm)
			if e != nil {
				revoked <- false
				return
			}
			defer r.Body.Close()
			body, e := io.ReadAll(r.Body)
			revoked <- e == nil && r.StatusCode == status && !strings.Contains(string(body), "Fixture Contact")
		}()
		select {
		case <-checking:
		case <-time.After(3 * time.Second):
			t.Fatal("warm report skipped owner")
		}
		call("REPORT", collection, query, 503)
		change()
		close(resume)
		if !<-revoked {
			t.Fatal("warm response survived concurrent invalidation")
		}
	}
	checkpoint, err := os.ReadFile(ledger)
	must(err)
	duringValidation(func() { must(os.WriteFile(ledger, []byte("{}"), 0600)) }, 503)
	must(os.WriteFile(ledger, checkpoint, 0600))
	duringValidation(func() {
		config["devices"] = []row{}
		save()
	}, 403)
	call("REPORT", collection, query, 401)
	grant["scope"] = "all"
	grant["calendar_identities"] = []string{other}
	config["devices"] = []row{grant}
	save()
	block.Store(true)
	slow, err := http.NewRequest("GET", origin+"/vulti/calendar-2/"+digest("sample")+".ics", nil)
	must(err)
	slow.Header.Set("Authorization", auth)
	finished := make(chan int, 1)
	go func() {
		result, err := client.Do(slow)
		if err != nil {
			finished <- 0
			return
		}
		result.Body.Close()
		finished <- result.StatusCode
	}()
	select {
	case <-entered:
	case <-time.After(3 * time.Second):
		t.Fatal("calendar scan did not start")
	}
	call("PROPFIND", "/vulti/", "", 207)
	call("GET", "/vulti/calendar-2/"+digest("sample")+".ics", "", 503)
	// The real owner handles requests serially. Unlike the synthetic peer,
	// it cannot answer contact queries during a calendar scan.
	queued := calls.Load()
	phone, e := http.NewRequest("PROPFIND", origin+"/vulti/contacts/", nil)
	must(e)
	phone.Header.Set("Authorization", auth)
	phone.Header.Set("Depth", "0")
	static, e := client.Do(phone)
	must(e)
	staticData, e := io.ReadAll(static.Body)
	static.Body.Close()
	must(e)
	if static.StatusCode != 207 || !strings.Contains(string(staticData), "Proton Contacts") || calls.Load() != queued {
		t.Fatal("discovery queued behind serialized owner")
	}
	body := sync("contacts", "", 207)
	close(release)
	if <-finished != 200 {
		t.Fatal("calendar scan did not recover")
	}
	_, token, ok := strings.Cut(body, "<D:sync-token>")
	if !ok {
		t.Fatal("missing token")
	}
	token, _, _ = strings.Cut(token, "</D:sync-token>")
	sync(alias, token, 403)
	conflict.Store(true)
	grant["scope"] = "contacts-delete"
	delete(grant, "calendar_identities")
	save()
	options(false)
	file := "/vulti/contacts/" + digest("person") + ".vcf"
	if data := call("GET", file, "", 200); data != card {
		t.Fatal("lost committed record", data)
	}
	call("DELETE", file, "", 409)
	call("DELETE", file, "", 409)
	health, e := os.ReadFile(filepath.Join(dir, "health.json"))
	must(e)
	var metrics struct {
		Instance    string
		Collections map[string]struct {
			Phase                           string
			Failed, Blocked, Groups, Report int
		}
	}
	must(json.Unmarshal(health, &metrics))
	h := metrics.Collections["contacts"]
	if !strings.Contains(manage(true, "--status"), `"running":true`) || !strings.Contains(manage(true, "--health"), `"phase":"quarantine"`) {
		t.Fatal("health command")
	}
	manage(false, "--report-health", digest("wrong-marker"))
	manage(true, "--report-health", metrics.Instance)
	if h.Phase != "quarantine" || h.Failed != 1 || h.Blocked != 2 || h.Groups != 1 || h.Report == 0 || strings.Contains(string(health), "person") || strings.Contains(string(health), ".vcf") {
		t.Fatal("health boundary")
	}
	unauth, e := client.Get(origin + "/")
	must(e)
	unauth.Body.Close()
	if unauth.StatusCode != 401 || metrics.Instance == "" || unauth.Header.Get("X-VultiMail-DAV") != metrics.Instance || unauth.Header.Get("WWW-Authenticate") == "" {
		t.Fatal("health marker")
	}
	conflict.Store(false)
	throttle.Store(true)
	start := calls.Load()
	req, e := http.NewRequest("GET", origin+file, nil)
	must(e)
	req.Header.Set("Authorization", auth)
	resp, e := client.Do(req)
	must(e)
	limited, e := io.ReadAll(resp.Body)
	resp.Body.Close()
	must(e)
	if resp.StatusCode != 429 || resp.Header.Get("Retry-After") != "53" || len(limited) != 0 || calls.Load() != start+1 {
		t.Fatal("throttled scan retried, lost delay or served prior data")
	}
	health, e = os.ReadFile(filepath.Join(dir, "health.json"))
	must(e)
	var throttled struct {
		Collections map[string]struct {
			Phase string
			Retry int64
		}
	}
	must(json.Unmarshal(health, &throttled))
	if status := throttled.Collections["contacts"]; status.Phase != "retrying" || status.Retry < time.Now().Unix()+45 {
		t.Fatal("scan retry missing from health")
	}
	throttle.Store(false)
	grant["scope"] = "all"
	grant["calendar_identities"] = []string{other}
	save()
	stop()
	files, e := filepath.Glob(filepath.Join(dir, "sync-*.json"))
	must(e)
	if len(files) != 2 {
		t.Fatal("expected two private checkpoints")
	}
	for _, file := range files {
		data, e := os.ReadFile(file)
		must(e)
		for _, secret := range []string{key, auth, "Fixture Contact", "Meeting", "BEGIN:VCARD", "person"} {
			if strings.Contains(string(data), secret) {
				t.Fatal("private data leaked to index")
			}
		}
	}
	deleted.Store(true)
	launch()
	delta := sync("contacts", token, 207)
	if !strings.Contains(delta, "404 Not Found") || !strings.Contains(delta, digest("person")) {
		t.Fatal("missing tombstone after restart")
	}
	bulk.Store(true)
	pauseBulk.Store(true)
	const contacts = "/vulti/contacts/"
	inventory, e := http.NewRequest("REPORT", origin+contacts, strings.NewReader(`<sync-collection xmlns="DAV:"><sync-token/><sync-level>1</sync-level><prop><getetag/></prop></sync-collection>`))
	must(e)
	inventory.Header.Set("Authorization", auth)
	bulkResult := make(chan string, 1)
	go func() {
		res, err := client.Do(inventory)
		if err != nil {
			bulkResult <- ""
			return
		}
		defer res.Body.Close()
		content, err := io.ReadAll(res.Body)
		if err != nil || res.StatusCode != 207 {
			bulkResult <- ""
			return
		}
		bulkResult <- string(content)
	}()
	select {
	case <-bulkEntered:
	case <-time.After(3 * time.Second):
		t.Fatal("inventory never entered")
	}
	during := calls.Load()
	call("OPTIONS", contacts, "", 200)
	call("PROPFIND", contacts, "", 503)
	sync("contacts", "", 503)
	props := `<D:propfind xmlns:D="DAV:" xmlns:S="http://calendarserver.org/ns/"><D:prop><D:displayname/><D:sync-token/><D:getetag/><S:getctag/></D:prop></D:propfind>`
	discovery, e := http.NewRequest("PROPFIND", origin+contacts, strings.NewReader(props))
	must(e)
	discovery.Header.Set("Authorization", auth)
	discovery.Header.Set("Depth", "0")
	response, e := client.Do(discovery)
	must(e)
	metadata, e := io.ReadAll(response.Body)
	response.Body.Close()
	must(e)
	if response.StatusCode != 207 || !strings.Contains(string(metadata), "Proton Contacts") || !strings.Contains(string(metadata), "503 Service Unavailable") || strings.Contains(string(metadata), "https://vultimail.invalid/sync/") || calls.Load() != during {
		t.Fatal("cold discovery must return only static collection data")
	}
	close(bulkRelease)
	full := <-bulkResult
	if strings.Count(full, ".vcf</D:href>") != 2969 {
		t.Fatal("bulk inventory truncated")
	}
	hrefs := ""
	for i := 0; i < 50; i++ {
		hrefs += "<D:href>" + contacts + digest(fmt.Sprintf("person-%d", i)) + ".vcf</D:href>"
	}
	multi := call("REPORT", contacts, `<C:addressbook-multiget xmlns:D="DAV:" xmlns:C="urn:ietf:params:xml:ns:carddav"><D:prop><D:getetag/><C:address-data/></D:prop>`+hrefs+"</C:addressbook-multiget>", 207)
	if strings.Count(multi, "BEGIN:VCARD") != 50 {
		t.Fatal("phone multiget failed after delayed response")
	}
	bulk.Store(false)
	sync("contacts", "", 207)
	grant["calendar_identities"] = []string{base}
	save()
	before := calls.Load()
	call("PROPFIND", "/vulti/calendar-2/", "", 403)
	if calls.Load() != before {
		t.Fatal("revoked grant reached owner")
	}
	issue := exec.Command(bin)
	issue.Env = []string{"VULTIDAV_ISSUE_TICKET=1"}
	out, e := issue.Output()
	must(e)
	var invite row
	must(json.Unmarshal(out, &invite))
	ticket := invite["ticket"].(string)
	if len(ticket) != 43 || digest(ticket) != invite["ticket_sha256"] {
		t.Fatal("bad ticket")
	}
	delete(invite, "ticket")
	invite["username"] = "phone"
	invite["label"] = "phone"
	invite["origin"] = "https://dav.example.invalid"
	invite["scope"] = "contacts"
	config["devices"] = []row{invite}
	save()
	auth = ""
	url := "/pair/" + ticket + ".json"
	call("HEAD", url, "", 404)
	credentials := call("GET", url, "", 200)

	call("GET", url, "", 404)
	var profile struct {
		BaseRoot  string
		BasicAuth struct{ Username, Password string }
	}
	must(json.Unmarshal([]byte(credentials), &profile))
	if profile.BaseRoot != invite["origin"] || profile.BasicAuth.Username != "phone" || len(profile.BasicAuth.Password) != 43 {
		t.Fatal("bad profile")
	}
	auth = "Basic " + base64.StdEncoding.EncodeToString([]byte("phone:"+profile.BasicAuth.Password))
	call("PROPFIND", "/vulti/", "", 207)
	call("GET", "/vulti/default/", "", 403)
	stop()
	data, e := os.ReadFile(filepath.Join(dir, "device-"+digest(ticket)+".json"))
	must(e)
	if strings.Contains(string(data), profile.BasicAuth.Password) || strings.Contains(string(data), auth) || !strings.Contains(string(data), `"pending_until":0`) {
		t.Fatal("invalid pairing state")
	}
	launch()
	manage(false, "--health")
	call("GET", url, "", 404)
	call("PROPFIND", "/vulti/", "", 207)
	manage(true, "--device-calendars", "phone")
	if !strings.Contains(call("PROPFIND", "/vulti/", "", 207), "/vulti/default/") {
		t.Fatal("missing calendar access")
	}
	manage(true, "--device-contacts-only", "phone")
	call("PROPFIND", "/vulti/default/", "", 403)
	if manage(true, "devices") != "phone contacts\n" {
		t.Fatal("device list")
	}
	manage(false, "revoke", "other")
	manage(true, "--revoke", "phone")
	manage(false, "revoke", "phone")
	call("PROPFIND", "/vulti/", "", 401)
}

// No provider or real browser. Simulate an owner-side approval file after
// checking the browser reference against the historical encoding.
func TestBrowserApproval(t *testing.T) {
	bin := os.Getenv("VULTIDAV_BLOOD_BIN")
	if bin == "" {
		t.Skip("set VULTIDAV_BLOOD_BIN")
	}
	if !filepath.IsAbs(bin) || os.Geteuid() == 0 {
		t.Fatal("isolated non-root DAV fixture required")
	}
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	dir, err := os.MkdirTemp("/tmp", "dav-browser-")
	must(err)
	defer os.RemoveAll(dir)
	digest := func(value string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(value))) }
	type row = map[string]any
	write := func(name string, data row) {
		t.Helper()
		b, err := json.Marshal(data)
		must(err)
		must(os.WriteFile(filepath.Join(dir, name), b, 0600))
	}
	const host = "setup.example.invalid"
	const origin = "https://" + host
	const dav = "https://dav.example.invalid"
	const socket = "/tmp/fixture"
	const address = "fixture@example.invalid"
	const start = "20261224T000000Z"
	const end = "20261225T000000Z"
	key, account, cal := digest("test-key"), digest("owner"), digest("default")
	write("config.json", row{"uid": os.Geteuid(), "socket": socket, "token": key, "address": address, "account_identity": account, "calendar_identity": cal,
		"start": start, "end": end, "devices": []row{}})
	write("browser.json", row{"auth": origin, "dav": dav})
	binding, err := json.Marshal([]string{socket, strconv.Itoa(os.Geteuid()), key, account, cal, address, start, end, "[]"})
	must(err)
	pinned := digest(digest(string(binding)) + "|" + origin + "|" + dav)
	cmd := exec.Command(bin, "serve")
	cmd.Env = []string{"VULTIDAV_CONFIG_DIR=" + dir}
	out, err := cmd.StdoutPipe()
	must(err)
	must(cmd.Start())
	defer func() { cmd.Process.Kill(); cmd.Wait() }()
	line, err := bufio.NewReader(out).ReadString('\n')
	must(err)
	port, err := strconv.ParseUint(strings.TrimSpace(line), 10, 16)
	must(err)
	client := http.Client{Timeout: 4 * time.Second, Transport: &http.Transport{}, CheckRedirect: func(*http.Request, []*http.Request) error { return http.ErrUseLastResponse }}
	token := ""
	invoke := func(method, path, from, body string, status int) string {
		t.Helper()
		req, err := http.NewRequest(method, fmt.Sprintf("http://127.0.0.1:%d%s", port, path), strings.NewReader(body))
		must(err)
		req.Host = host
		req.Header.Set("Origin", from)
		req.Header.Set("Content-Type", "application/x-www-form-urlencoded")
		if token != "" {
			req.AddCookie(&http.Cookie{Name: "__Host-vultidav", Value: token})
		}
		response, err := client.Do(req)
		must(err)
		defer response.Body.Close()
		data, err := io.ReadAll(response.Body)
		must(err)
		if response.StatusCode != status || response.Header.Get("Cache-Control") != "no-store" || strings.Contains(string(data), key) {
			t.Fatalf("unexpected setup response %d, expected %d", response.StatusCode, status)
		}
		if status == 303 {
			cookies := response.Cookies()
			if len(cookies) != 1 || !cookies[0].Secure || !cookies[0].HttpOnly || cookies[0].SameSite != http.SameSiteStrictMode || cookies[0].MaxAge != 900 || len(cookies[0].Value) != 43 {
				t.Fatal("bad browser cookie")
			}
			token = cookies[0].Value
		}
		return string(data)
	}
	invoke("GET", "/", origin, "", 200)
	invoke("POST", "/begin", dav, "", 403)
	invoke("GET", "/setup", origin, "", 403)
	invoke("GET", "/vulti/", origin, "", 404)
	for _, phone := range []string{"pixel", "iphone"} {
		invoke("POST", "/begin", origin, "", 303)
		sum := sha256.Sum256([]byte(token))
		code := base32.StdEncoding.EncodeToString(sum[:10])
		waiting := invoke("GET", "/setup", origin, "", 200)
		if !strings.Contains(strings.ReplaceAll(waiting, " ", ""), code) || strings.Contains(waiting, token) {
			t.Fatal("invalid reference")
		}
		form := "phone=" + phone + "&label=" + phone + "&cal=default"
		invoke("POST", "/device", origin, form, 403)
		approve := func(pin string, expires int64) {
			write("approval-"+digest(code)+".json", row{"binding": pin, "expires": expires})
		}
		now := time.Now().Unix()
		approve("wrong", now+60)
		invoke("POST", "/device", origin, form, 403)
		approve(pinned, now-1)
		invoke("GET", "/setup", origin, "", 403)
		approve(pinned, now+60)
		if !strings.Contains(invoke("GET", "/setup", origin, "", 200), "Select services") {
			t.Fatal("missing choices")
		}
		invoke("POST", "/device", dav, form, 403)
		invoke("POST", "/device", origin, form+"&label=other", 403)
		invoke("POST", "/device", origin, form+"&cal=default", 403)
		invoke("POST", "/device", origin, form+"&cal=calendar-9", 403)
		result := invoke("POST", "/device", origin, form, 200)
		if phone == "pixel" {
			_, img, found := strings.Cut(result, "data:image/svg+xml;base64,")
			encoded, _, closed := strings.Cut(img, `"`)
			svg, err := base64.StdEncoding.DecodeString(encoded)
			if !found || !closed || err != nil || !strings.HasPrefix(string(svg), "<svg ") || !strings.HasSuffix(string(svg), "</svg>") || strings.Contains(string(svg), "/pair/") {
				t.Fatal("invalid private setup image")
			}
		}
		if phone == "pixel" && !strings.Contains(result, "davx5://setup?config="+dav+"/pair/") {
			t.Fatal("missing DAVx5 setup URI")
		}
		if phone == "iphone" && !strings.Contains(result, "Password</p><code>") {
			t.Fatal("missing setup instructions")
		}
		invoke("POST", "/device", origin, form, 403)
	}
}

func TestStandaloneDAV(t *testing.T) {
	bin := os.Getenv("VULTIDAV_BLOOD_BIN")
	if bin == "" {
		t.Skip("set VULTIDAV_BLOOD_BIN")
	}
	if !filepath.IsAbs(bin) || os.Geteuid() == 0 {
		t.Fatal("requires isolated unprivileged user")
	}
	must := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	dir, err := os.MkdirTemp("/tmp", "dav-multi-")
	must(err)
	defer os.RemoveAll(dir)
	digest := func(value string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(value))) }
	type row = map[string]any
	reserve, err := net.Listen("tcp4", "127.0.0.1:0")
	must(err)
	port := reserve.Addr().(*net.TCPAddr).Port
	site := filepath.Join(dir, "server.toml")
	names := []string{"first", "second"}
	header := map[string]string{}
	configs := map[string]row{}
	save := func(name string) {
		b, e := json.Marshal(configs[name])
		must(e)
		must(os.WriteFile(filepath.Join(dir, name, "config.json"), b, 0600))
	}
	toml := fmt.Sprintf("origin = 'https://dav.example.invalid'\nmax_parallel = 1\nport = %d\n", port)
	toml += "[invitations]\nsender='owner@example.invalid'\npublic_key='" + digest("issuer") + "'\n"
	for _, name := range names {
		must(os.Mkdir(filepath.Join(dir, name), 0700))
		address := name + "@example.invalid"
		toml += fmt.Sprintf("[users.%s]\naddress='%s'\ncalendars=[{name='%s calendar',color='112233'}]\n", name, address, name)
		header[name] = "Basic " + base64.StdEncoding.EncodeToString([]byte("vulti:"+rand.Text()+rand.Text()))
		cal := digest(name + "-default")
		configs[name] = row{"uid": os.Geteuid(), "socket": "/tmp/unavailable-" + name, "token": digest(name + "-token"), "address": address,
			"account_identity": digest(name), "calendar_identity": cal, "start": "20261224T000000Z", "end": "20261225T000000Z",
			"devices":   []row{{"label": "phone", "scope": "calendar", "authorization_sha256": digest(header[name])}},
			"calendars": []row{{"alias": "default", "title": name + " calendar", "identity": cal, "color": "112233"}}}
	}
	must(os.WriteFile(site, []byte(toml), 0600))
	command := func(args ...string) *exec.Cmd {
		cmd := exec.Command(bin, append([]string{"--config", site, "--state", dir}, args...)...)
		cmd.Env = []string{}
		return cmd
	}
	checked, err := command("check").Output()
	must(err)
	if !strings.Contains(string(checked), "Users = 2, max_parallel = 1.") {
		t.Fatal("missing standalone summary")
	}
	output, err := command("serve").CombinedOutput()
	if exit, ok := err.(*exec.ExitError); !ok || exit.ExitCode() != 3 || !strings.Contains(string(output), "no matching enrolled accounts") || strings.Contains(string(output), "@") {
		t.Fatal("expected safe enrollment diagnostic", err, string(output))
	}
	for _, name := range names {
		save(name)
	}
	must(reserve.Close())
	receiverPort := "5241"
	if port == 5241 {
		receiverPort = "5242"
	}
	must(command("export-invitations", receiverPort).Run())
	if command("export-invitations", receiverPort).Run() == nil {
		t.Fatal("overwrote receiver configuration")
	}
	encoded, err := os.ReadFile(filepath.Join(dir, "family.json"))
	must(err)
	var issuer row
	must(json.Unmarshal(encoded, &issuer))
	if issuer["public_key"] != digest("issuer") || issuer["accounts"].(row)["first"] != "first@example.invalid" {
		t.Fatal("receiver configuration lacks membership or public key")
	}
	cmd := command("serve")
	out, err := cmd.StdoutPipe()
	must(err)
	must(cmd.Start())
	defer func() { cmd.Process.Kill(); cmd.Wait() }()
	line, err := bufio.NewReader(out).ReadString('\n')
	must(err)
	if strings.TrimSpace(line) != strconv.Itoa(port) {
		t.Fatal("configured port")
	}
	client := http.Client{Timeout: 4 * time.Second, Transport: &http.Transport{}}
	probe := func(name, host string, status int) string {
		t.Helper()
		req, e := http.NewRequest("PROPFIND", fmt.Sprintf("http://127.0.0.1:%d/vulti/", port), nil)
		must(e)
		req.Header.Set("Authorization", header[name])
		req.Header.Set("Depth", "1")
		req.Host = host
		res, e := client.Do(req)
		must(e)
		defer res.Body.Close()
		body, e := io.ReadAll(res.Body)
		must(e)
		if res.StatusCode != status {
			t.Fatalf("account %s received %d, expected %d", name, res.StatusCode, status)
		}
		return string(body)
	}
	const host = "dav.example.invalid"
	for i, name := range names {
		xml := probe(name, host, 207)
		if !strings.Contains(xml, name+" calendar") || strings.Contains(xml, names[1-i]+" calendar") {
			t.Fatal("cross-account disclosure")
		}
	}
	probe("first", "other.example.invalid", 404)
	probe("", host, 401)
	configs["first"]["devices"] = configs["second"]["devices"]
	save("first")
	probe("second", host, 403)
	must(command("revoke", "first", "phone").Run())
	probe("first", host, 401)
	probe("second", host, 207)
}
