package main

import (
	"bufio"
	"bytes"
	"context"
	"crypto/sha1"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"syscall"
	"testing"
	"time"
)

type obj = map[string]any

// Independent UUIDv5 reference reproducing Android identifiers from 1952659.
func importUID(properties string, ordinal int) string {
	ns := []byte{0x6b, 0xa7, 0xb8, 0x11, 0x9d, 0xad, 0x11, 0xd1, 0x80, 0xb4, 0x00, 0xc0, 0x4f, 0xd4, 0x30, 0xc8}
	id := sha1.Sum(append(ns, fmt.Sprintf("vultimail:android:%x:%d", sha256.Sum256([]byte(properties)), ordinal)...))
	id[6] = id[6]&15 | 80
	id[8] = id[8]&63 | 128
	return fmt.Sprintf("%x-%x-%x-%x-%x", id[:4], id[4:6], id[6:8], id[8:10], id[10:16])
}
func importBody(uid, content string) string {
	return "BEGIN:VCARD\r\nVERSION:4.0\r\nPRODID:-//protonlite//EN\r\n" + content + "\r\nUID:" + uid + "\r\nEND:VCARD\r\n"
}
func importName(n int) string { return fmt.Sprintf("FN:Private %d", n) }
func importContact(n int) string {
	name := importName(n)
	return importBody(importUID(name, 1), name)
}

func init() {
	if filepath.Base(os.Args[0]) == "import-fixture-relay" {
		fakeImportMCP(filepath.Dir(os.Args[0]))
		os.Exit(0)
	}
}

// This fake stdio relay is used only by the separately linked mock. It
// verifies prior requests from the client before returning the next frame.
func fakeImportMCP(dir string) {
	scenario, err := os.ReadFile(dir + "/scenario")
	if err != nil {
		panic(err)
	}
	mode := string(scenario)
	record := func(s string) {
		f, e := os.OpenFile(dir+"/calls", os.O_APPEND|os.O_WRONLY|os.O_CREATE, 0600)
		if e != nil {
			panic(e)
		}
		fmt.Fprintln(f, s)
		f.Close()
	}
	db := []string{}
	if mode == "resume" {
		for i := -28; i < 1987; i++ {
			db = append(db, importContact(i))
		}
	}
	if mode == "collision" {
		db = append(db, strings.Replace(importContact(0), "Private", "Changed", 1))
	}
	if mode == "revision" {
		db = append(db, importContact(0))
	}
	if mode == "duplicate" {
		db = append(db, importContact(0), importContact(0))
	}
	in := bufio.NewScanner(os.Stdin)
	in.Buffer(nil, 4<<20)
	out := json.NewEncoder(os.Stdout)
	scans, writes := 0, 0
	throttled, initialized, probed := false, false, false
	var delayed string
	for in.Scan() {
		var q struct {
			ID     int
			Method string
			Params struct {
				Name      string
				Arguments struct {
					Page          int
					Export        bool
					Address, Path string
					Vcards        []string
				}
			}
		}
		if json.Unmarshal(in.Bytes(), &q) != nil {
			panic("bad frame")
		}
		result := obj{}
		switch q.Method {
		case "initialize":
			result["protocolVersion"] = "2025-06-18"
		case "notifications/initialized":
			initialized = true
			continue
		case "tools/list":
			if !initialized {
				panic("not initialized")
			}
			result["tools"] = []obj{{"name": "capabilities"}, {"name": "list_contact_records"}, {"name": "check_contact_account"}, {"name": "create_contacts"}, {"name": "read_contact"}}
		case "tools/call":
			a := q.Params.Arguments
			body := obj{}
			failure := ""
			if q.Params.Name != "capabilities" && !probed {
				panic("unprobed")
			}
			switch q.Params.Name {
			case "capabilities":
				if !bytes.Contains(in.Bytes(), []byte(`"check_services":true`)) {
					panic("unchecked status")
				}
				probed = true
				body = obj{"backend": "protonlite", "status": obj{"contacts": "connected"}}
			case "check_contact_account":
				body = obj{"matches": a.Address == "test@example.invalid" && mode != "mismatch", "account_identity": strings.Repeat("b", 64)}
			case "list_contact_records":
				size := 500
				if !a.Export && a.Page == 0 {
					scans++
					if scans == 5 && delayed != "" {
						db = append(db, delayed)
					}
				}
				if a.Export {
					size = 50
					if mode == "resume" && !throttled && a.Page == 40 {
						throttled = true
						failure = "Contact read throttled (retry after 16s)."
					}
					if mode == "resume" && a.Page == 39 {
						record("page39")
					}
				}
				rows := []obj{}
				for i := a.Page * size; i < len(db) && i < (a.Page+1)*size; i++ {
					row := obj{"contact_id": fmt.Sprint(i)}
					if mode == "revision" && !a.Export {
						row["revision"] = fmt.Sprint(scans)
					}
					if a.Export {
						if i == 0 && mode == "resume" {
							rows = append(rows, obj{"contact_id": "1", "content": db[1]})
							continue
						}
						row["content"] = db[i]
					}
					rows = append(rows, row)
				}
				body = obj{"items": rows, "total": len(db), "more": len(db) > (a.Page+1)*size}
			case "read_contact":
				if a.Path != "0" {
					panic("unexpected fallback")
				}
				body = obj{"path": a.Path, "content": db[0]}
			case "create_contacts":
				writes++
				record(fmt.Sprintf("write %d", len(a.Vcards)))
				group := a.Vcards
				if mode == "resume" && writes == 1 {
					failure = "Contact write unconfirmed (APIError, HTTP 429, retry after 38s, 9/10 requests acknowledged, unconfirmed 10). Inspect before retrying."
					delayed = group[96]
					group = group[:96]
				}
				if mode == "denied" {
					failure = "Contact write unconfirmed (APIError, HTTP 403). Inspect before retrying."
					group = nil
				}
				if mode == "acknowledged" {
					failure = "Contact write unconfirmed (ReadTimeout, 1/2 requests acknowledged, unconfirmed 2). Inspect before retrying."
					group = nil
				}
				paths := []string{}
				for _, v := range group {
					switch mode {
					case "resume":
						if v != importContact(len(db)-28) {
							panic("unexpected UID or replay")
						}
					case "android":
						expected := importBody(importUID("FN:Joë\r\nTEL;TYPE=CELL:+01 (20) 05\r\nPHOTO;ENCODING=b;TYPE=JPEG:YWJjZGVm\r\nEMAIL;TYPE=HOME;TYPE=INTERNET:x@example.org\r\nEMAIL;TYPE=PREF:y@example.org", len(db)+1), "FN:Joë\r\nTEL;TYPE=CELL:+01 (20) 05\r\nPHOTO:data:image/jpeg;base64,YWJjZGVm\r\nitem1.EMAIL;PREF=2;TYPE=HOME,INTERNET:x@example.org\r\nitem2.EMAIL;PREF=1:y@example.org")
						if v != expected {
							panic("incorrect Android v4 upgrade")
						}
					}
					paths = append([]string{fmt.Sprint(len(db))}, paths...)
					db = append(db, v)
				}
				body = obj{"paths": paths}
			default:
				panic("unexpected operation")
			}
			result = obj{"structuredContent": body, "isError": false}
			if failure != "" {
				result = obj{"isError": true, "content": []obj{{"type": "text", "text": failure}}}
			}
		default:
			panic("invalid method")
		}
		if out.Encode(obj{"jsonrpc": "2.0", "id": q.ID, "result": result}) != nil {
			return
		}
	}
}

func TestImport(t *testing.T) {
	bin := os.Getenv("VULTIMAIL_TOOLS_MOCK_BIN")
	if bin == "" {
		t.Skip("separately linked fixture required")
	}
	if !filepath.IsAbs(bin) || filepath.Base(bin) != "vultimail-tools-mock" {
		t.Fatal("invalid fixture")
	}
	for _, mode := range []string{"android", "resume", "preview", "offline", "pilot", "collision", "duplicate", "mismatch", "denied", "acknowledged", "digest", "permissions", "locked", "revision"} {
		t.Run(mode, func(t *testing.T) {
			d, err := os.MkdirTemp("/tmp", "vm-import-")
			if err != nil {
				t.Fatal(err)
			}
			defer os.RemoveAll(d)
			write := func(name, data string, perm os.FileMode) {
				if err := os.WriteFile(d+"/"+name, []byte(data), perm); err != nil {
					t.Fatal(err)
				}
			}
			exe, err := os.Executable()
			if err != nil {
				t.Fatal(err)
			}
			if err := os.Symlink(exe, d+"/import-fixture-relay"); err != nil {
				t.Fatal(err)
			}
			write("scenario", mode, 0600)
			count := 20
			if mode == "resume" {
				count = 2941
			}
			var f strings.Builder
			for i := 0; i < count; i++ {
				f.WriteString("BEGIN:VCARD\r\nVERSION:2.1\r\n")
				if mode == "android" {
					f.WriteString("FN;CHARSET=UTF-8;ENCODING=QUOTED-PRINTABLE:Jo=C3=AB=\r\n\r\nTEL;CELL:+01 (20) 05\r\nPHOTO;ENCODING=BASE64;JPEG:YWJj\r\n ZGVm\r\n\r\nEMAIL;HOME;INTERNET:x@example.org\r\nEMAIL;PREF:y@example.org\r\n")
				} else {
					f.WriteString(importName(i) + "\r\n")
				}
				f.WriteString("END:VCARD\r\n")
			}
			input := f.String()
			if mode == "android" {
				input = "\r" + strings.ReplaceAll(input, "\r\n", "\r") + "\r"
			}
			write("input", input, 0600)
			if mode == "locked" {
				lock, err := os.Open(d + "/input")
				if err != nil {
					t.Fatal(err)
				}
				defer lock.Close()
				if err = syscall.Flock(int(lock.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
					t.Fatal(err)
				}
			}
			hash := fmt.Sprintf("%x", sha256.Sum256([]byte(input)))
			if mode == "digest" {
				hash = strings.Repeat("0", 64)
			}
			if mode == "permissions" {
				if err := os.Chmod(d+"/input", 0644); err != nil {
					t.Fatal(err)
				}
			}
			args := []string{"import", d + "/input", "--account", "test@example.invalid", "--expected", fmt.Sprint(count), "--sha256", hash}
			switch mode {
			case "offline":
				args = append(args, "--offline")
			case "preview":
			case "pilot":
				args = append(args, "--apply", "--limit", "5", "--batch-size", "3")
			default:
				args = append(args, "--apply")
			}
			ctx, cancel := context.WithTimeout(context.Background(), 45*time.Second)
			defer cancel()
			cmd := exec.CommandContext(ctx, bin, args...)
			cmd.Env = []string{"VULTIMAIL_TOOLS_RELAY=" + d + "/import-fixture-relay"}
			out, err := cmd.CombinedOutput()
			log, _ := os.ReadFile(d + "/calls")
			calls := string(log)
			fail := map[string]bool{"locked": true, "revision": true, "permissions": true, "digest": true, "duplicate": true, "mismatch": true, "collision": true, "denied": true, "acknowledged": true}[mode]
			if fail != (err != nil) || ctx.Err() != nil || bytes.Contains(out, []byte("Private 0")) || bytes.Contains(out, []byte("example.invalid")) {
				t.Fatalf("case %s, err %v, calls %s", mode, err, calls)
			}
			writes := ""
			for _, line := range strings.Split(calls, "\n") {
				if strings.HasPrefix(line, "write ") {
					writes += line + "\n"
				}
			}
			expected := ""
			switch mode {
			case "resume":
				expected = "write 100\nwrite 3\n" + strings.Repeat("write 100\n", 8) + "write 54\n"
				if strings.Count(calls, "page39") != 5 || !bytes.Contains(out, []byte("Verified 2941 of 2941, remaining 0.")) {
					t.Fatal("failed verification", calls)
				}
			case "pilot":
				expected = "write 3\nwrite 2\n"
			case "android", "denied", "acknowledged":
				expected = "write 20\n"
			}
			if writes != expected {
				t.Fatalf("unexpected calls %s", calls)
			}
		})
	}
}

// Check the full JSON-RPC framing and defaults with the compiled worker.
// The relay here is a temporary wrapper around the test socket. Only the
// mock-linked CLI and mock owner may participate. This is preview-only.
func TestImportWorkerPreview(t *testing.T) {
	bin, owner, worker := os.Getenv("VULTIMAIL_TOOLS_MOCK_BIN"), os.Getenv("VULTIMAIL_AUTH_MOCK_BIN"), os.Getenv("VULTIMAIL_BLOOD_BIN")
	if worker == "" || owner == "" || bin == "" {
		t.Skip("requires all three synthetic binaries")
	}
	if !filepath.IsAbs(worker) || !filepath.IsAbs(bin) || !filepath.IsAbs(owner) || filepath.Base(bin) != "vultimail-tools-mock" || filepath.Base(owner) != "vultimail-auth-mock" {
		t.Fatal("invalid synthetic executable")
	}
	d, err := os.MkdirTemp("/tmp", "vm-import-stack-")
	if err != nil {
		t.Fatal(err)
	}
	defer os.RemoveAll(d)
	write := func(path string, value any) {
		b, err := json.Marshal(value)
		if err != nil {
			t.Fatal(err)
		}
		if err := os.WriteFile(d+"/"+path, b, 0600); err != nil {
			t.Fatal(err)
		}
	}
	const email = "fixture@example.invalid"
	fp, token := strings.Repeat("A", 40), strings.Repeat("a", 64)
	grants := []string{"contact_details", "contact_edit", "contact_create"}
	write("config.json", obj{"backend": "protonlite", "protonlite": obj{"uid": os.Geteuid(), "token": token, "services": []string{"contacts", "calendar"}, "grants": append(grants, "event_edit")}})
	write("policy.json", obj{"fingerprint": fp, "token": token, "user_id": "fixture-owner", "address": email, "mail": true, "blocked_senders": []string{}, "contacts": true, "worker_contacts": true, "contact_grants": grants, "worker_calendar": true, "calendar_id": "test-calendar"})
	write("calendars.json", obj{"Code": 1000, "Calendars": []obj{{"ID": "test-calendar"}}})
	event := obj{"ID": "e1", "StartTime": 1798106400, "EndTime": 1798110000, "SharedEvents": []obj{{"Type": 0, "Data": "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:demo\r\nDTSTART:20261224T100000Z\r\nDTEND:20261224T110000Z\r\nSUMMARY:Fixture meeting\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"}}}
	write("events.json", obj{"Code": 1000, "Events": []obj{event}})
	write("event.json", obj{"Code": 1000, "Event": event})
	write("protonlite-session."+fp+".gpg", obj{"version": 1, "uid": "fixture-uid", "username": email, "access_token": "fixture-access", "refresh_token": "fixture-refresh", "salted_key_pass": ""})
	write("users.json", obj{"Code": 1000, "User": obj{"ID": "fixture-owner"}})
	write("addresses.json", obj{"Code": 1000, "Addresses": []obj{{"Email": email, "Status": 1, "ID": "fixture-address"}}})
	write("emails.json", obj{"Code": 1000, "Total": 0, "ContactEmails": []obj{}})
	write("index0.json", obj{"Code": 1000, "Total": 0, "Contacts": []obj{}})
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	server := exec.CommandContext(ctx, owner)
	server.Env = []string{"VULTIMAIL_AUTH_DIR=" + d, "VULTIMAIL_MOCK_DIR=" + d, "VM_BULK=1"}
	if err := server.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() { server.Process.Kill(); server.Wait() }()
	for i := 0; i < 500; i++ {
		if _, err := os.Stat(d + "/socket"); err == nil {
			break
		}
		if i == 499 {
			t.Fatal("missing owner socket")
		}
		time.Sleep(5 * time.Millisecond)
	}
	script := "#!/bin/sh\nexport CREDENTIALS_DIRECTORY=" + d + " VULTIMAIL_TEST_SOCKET=" + d + "/socket\nexec '" + strings.ReplaceAll(worker, "'", "'\\''") + "'\n"
	if err := os.WriteFile(d+"/relay", []byte(script), 0700); err != nil {
		t.Fatal(err)
	}
	source := []byte("BEGIN:VCARD\nVERSION:2.1\nFN:Test\nEND:VCARD\n")
	if err := os.WriteFile(d+"/input", source, 0600); err != nil {
		t.Fatal(err)
	}
	proc := exec.CommandContext(ctx, bin, "import", d+"/input", "--account", email, "--expected", "1", "--sha256", fmt.Sprintf("%x", sha256.Sum256(source)))
	proc.Env = []string{"VULTIMAIL_TOOLS_RELAY=" + d + "/relay"}
	out, err := proc.CombinedOutput()
	if err != nil || !bytes.Contains(out, []byte("Already verified 0, remaining 1.")) || bytes.Contains(out, []byte(email)) {
		t.Fatal("native preview failed", err)
	}
	for _, args := range [][]string{
		{"keygen", d + "/key"},
		{"create", d + "/archive", "--key", d + "/key", "--contacts", "--account", email, "--calendar", "default", "--start", "2026-12-24", "--end", "2026-12-25"},
		{"inspect", d + "/archive", "--key", d + "/key"},
	} {
		cmd := exec.CommandContext(ctx, bin, append([]string{"backup"}, args...)...)
		cmd.Env = proc.Env
		result, err := cmd.CombinedOutput()
		if err != nil || bytes.Contains(result, []byte(email)) || bytes.Contains(result, []byte("Fixture meeting")) || args[0] != "keygen" && (!bytes.Contains(result, []byte("default 1")) || !bytes.Contains(result, []byte("contacts 0"))) {
			t.Fatalf("worker backup %s failed %v", args[0], err)
		}
	}
}
