package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/aes"
	"crypto/cipher"
	"crypto/rand"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"regexp"
	"strings"
	"testing"
	"time"
)

type object = map[string]any

const card = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:person\r\nFN:Private fixture\r\nEND:VCARD\r\n"
const meeting = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:event\r\nDTSTAMP:20251001T120000Z\r\nDTSTART:20251101T120000Z\r\nDTEND:20251101T130000Z\r\nSUMMARY:Private fixture\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"

// In fixture mode the tools binary invokes a temporary symlink to this test.
// No process in this test can open a real connector.
func TestMain(m *testing.M) {
	if filepath.Base(os.Args[0]) != "fixture-relay" {
		os.Exit(m.Run())
	}
	base := filepath.Dir(os.Args[0]) + "/"
	state := func(name string) bool { _, err := os.Stat(base + name); return err == nil }
	a, p := strings.Repeat("a", 64), strings.Repeat("b", 64)
	if state("remapped") {
		p = strings.Repeat("d", 64)
	}
	scan := bufio.NewScanner(os.Stdin)
	for scan.Scan() {
		var req struct {
			ID     int
			Method string
			Params struct {
				Name      string
				Arguments object
			}
		}
		if json.Unmarshal(scan.Bytes(), &req) != nil {
			return
		}
		args := req.Params.Arguments
		result := object{}
		switch req.Method {
		case "initialize":
			if err := os.WriteFile(base+"opened", nil, 0600); err != nil {
				panic(err)
			}
			result["protocolVersion"] = "2025-06-18"
		case "notifications/initialized":
			continue
		case "tools/list":
			var tools []object
			for _, n := range strings.Fields("capabilities check_contact_account list_contact_records read_contact save_contact list_calendars list_events read_event save_event") {
				tools = append(tools, object{"name": n})
			}
			result["tools"] = tools
		case "tools/call":
			data := object{}
			switch req.Params.Name {
			case "capabilities":
				if args["check_services"] != true {
					return
				}
				data = object{"backend": "protonlite", "read_only": false, "grants": []string{"contact_details", "contact_edit", "contact_create", "event_edit", "event_create"}, "status": object{"contacts": "connected", "calendar": "connected"}}
			case "check_contact_account":
				data = object{"matches": args["address"] == "fixture@example.invalid", "account_identity": a}
			case "list_calendars":
				data = object{"account_identity": a, "connected": true, "selected_only": true, "calendars": []string{"default"}, "identities": object{"default": p}}
			case "list_contact_records":
				rows := []object{}
				if state("contact") {
					rows = append(rows, object{"contact_id": "person", "content": card})
				}
				data = object{"items": rows, "total": len(rows), "more": false}
			case "list_events":
				if args["calendar_identity"] != p || args["calendar"] != "default" {
					return
				}
				rows := []object{}
				if state("event") {
					rows = append(rows, object{"event_id": "event"})
				}
				data = object{"items": rows, "more": false}
			case "read_contact":
				data = object{"path": "person", "content": card, "etag": "tag"}
			case "read_event":
				if args["calendar_identity"] != p {
					return
				}
				data = object{"path": "event", "content": meeting, "etag": "tag"}
			case "save_contact", "save_event":
				path, name := "person", "contact"
				if req.Params.Name == "save_event" {
					if args["calendar_identity"] != p || args["icalendar"] != meeting {
						return
					}
					path, name = "event", "event"
				} else if args["vcard"] != card {
					return
				}
				f, err := os.OpenFile(base+"writes", os.O_CREATE|os.O_APPEND|os.O_WRONLY, 0600)
				if err != nil {
					return
				}
				f.WriteString(name + "\n")
				f.Close()
				if state(name) || os.WriteFile(base+name, nil, 0600) != nil || state("uncertain") {
					return
				}
				data["path"] = path
			default:
				return
			}
			result = object{"isError": false, "structuredContent": data}
		default:
			return
		}
		if json.NewEncoder(os.Stdout).Encode(object{"id": req.ID, "jsonrpc": "2.0", "result": result}) != nil {
			return
		}
	}
}

func TestBackupWorkflow(t *testing.T) {
	bin := os.Getenv("VULTIMAIL_TOOLS_MOCK_BIN")
	if !filepath.IsAbs(bin) || filepath.Base(bin) != "vultimail-tools-mock" {
		t.Fatal("expected isolated mock binary")
	}
	check := func(err error) {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
	}
	base, e := os.MkdirTemp("/tmp", "vm-snap-")
	check(e)
	defer os.RemoveAll(base)
	self, e := os.Executable()
	check(e)
	relay := base + "/fixture-relay"
	check(os.Symlink(self, relay))
	file := func(s string) string { return base + "/" + s }
	write := func(s string, data []byte) { check(os.WriteFile(file(s), data, 0600)) }
	read := func(s string) []byte { v, e := os.ReadFile(file(s)); check(e); return v }
	run := func(success bool, cmd string, opts ...string) string {
		t.Helper()
		ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
		defer cancel()
		proc := exec.CommandContext(ctx, bin, append([]string{"backup"}, append(strings.Fields(cmd), opts...)...)...)
		proc.Dir = base
		proc.Env = []string{"VULTIMAIL_TOOLS_RELAY=" + relay}
		out, err := proc.CombinedOutput()
		if (err == nil) != success || ctx.Err() != nil || bytes.Contains(out, []byte("Private fixture")) {
			t.Fatalf("unexpected %s %v %s", cmd, err, out)
		}
		return string(out)
	}
	run(true, "keygen key")
	run(false, "keygen key")
	write("contact", nil)
	write("event", nil)
	opts := " --key key --contacts --account fixture@example.invalid --calendar default"
	run(true, "create snap"+opts+" --start 2025-10-01 --end 2025-12-01")
	check(os.Remove(file("opened")))
	check(os.Symlink("missing", file("occupied")))
	run(false, "create snap"+opts)
	run(false, "create occupied"+opts)
	if _, err := os.Lstat(file("opened")); !os.IsNotExist(err) {
		t.Fatal("occupied destination contacted relay")
	}
	run(true, "inspect snap --key key")
	check(os.Chmod(file("key"), 0644))
	run(false, "inspect snap --key key")
	check(os.Chmod(file("key"), 0600))
	run(true, "extract snap --key key --directory out")
	if string(read("out/1-contacts.vcf")) != card || string(read("out/2-default.ics")) != meeting {
		t.Fatal("wrong extraction")
	}
	run(false, "extract snap --key key --directory out")
	magic := []byte("VultiMail backup 1\n")
	v := read("snap")
	block, e := aes.NewCipher(read("key"))
	check(e)
	aead, e := cipher.NewGCM(block)
	check(e)
	n := len(magic)
	if !bytes.HasPrefix(v, magic) || bytes.Contains(v, []byte("Private fixture")) {
		t.Fatal("bad v1 envelope")
	}
	plain, e := aead.Open(nil, v[n:n+12], v[n+12:], magic)
	check(e)
	var legacy object
	check(json.Unmarshal(plain, &legacy))
	legacy["started"] = "2025-11-01T00:00:00.000001+00:00"
	encoded, e := json.Marshal(legacy)
	check(e)
	iv := make([]byte, 12)
	_, e = rand.Read(iv)
	check(e)
	write("legacy", append(append(magic, iv...), aead.Seal(nil, iv, encoded, magic)...))
	run(true, "inspect legacy --key key")
	recordsOnly, e := json.Marshal(object{"records": legacy["records"]})
	check(e)
	_, e = rand.Read(iv)
	check(e)
	write("early", append(append(magic, iv...), aead.Seal(nil, iv, recordsOnly, magic)...))
	run(true, "extract early --key key --directory offline")
	if string(read("offline/1-contacts.vcf")) != card || string(read("offline/2-default.ics")) != meeting {
		t.Fatal("legacy extraction changed bytes")
	}
	run(false, "restore early"+opts)
	v[len(v)-1] ^= 1
	write("bad", v)
	run(false, "inspect bad --key key")
	remove := func(s string) { check(os.Remove(file(s))) }
	remove("contact")
	remove("event")
	restore := "restore legacy" + opts
	token := func(args string) string {
		t.Helper()
		r := run(true, args)
		m := regexp.MustCompile("--apply ([0-9a-f]{64})").FindStringSubmatch(r)
		if len(m) != 2 {
			t.Fatalf("no plan %s", r)
		}
		return m[1]
	}
	prior := token(restore)
	write("remapped", nil)
	run(false, restore, "--apply", prior)
	remove("remapped")
	selectOne := restore + " --only 1"
	run(true, selectOne, "--apply", token(selectOne))
	run(false, restore, "--apply", prior)
	write("uncertain", nil)
	plan := token(restore)
	run(false, restore, "--apply", plan)
	remove("uncertain")
	run(false, restore, "--apply", plan)
	if strings.Contains(run(true, restore), "--apply") || string(read("writes")) != "contact\nevent\n" {
		t.Fatal("duplicate submission")
	}
}
