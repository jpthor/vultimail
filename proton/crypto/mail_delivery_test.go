//go:build vmfixture

package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/base64"
	"encoding/json"
	"io"
	"maps"
	"mime"
	"mime/multipart"
	"net/mail"
	"os"
	"os/exec"
	"path/filepath"
	"reflect"
	"strings"
	"testing"
	"time"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

const testMailSender = "fixture@example.invalid"

type deliveryFixture struct {
	dir     string
	write   func(string, record)
	call    func(string, record) record
	ring    *pgp.KeyRing
	message record
}

func startDeliveryFixture(t *testing.T, grants ...string) deliveryFixture {
	t.Helper()
	var f deliveryFixture
	f.dir, f.write, f.call = startDriveFixture(t, record{"calendar_id": "fixture-calendar", "grants": grants, "senders": []string{testMailSender}}, func(dir string) {
		f.ring = prepareOutgoing(t, dir)
	})
	f.message = mailRecord(t, f.dir, "message.json")["Message"].(record)
	f.message["Unread"] = 1
	f.write("messages.json", record{"Code": 1000, "Messages": []record{f.message}})
	f.write("draft.json", record{"Code": 1000, "Message": record{"ID": "draft-1"}})
	f.write("send.json", record{"Code": 1000, "Sent": record{"ID": "sent-1"}})
	f.write("upload.json", record{"Code": 1000, "Attachment": record{"ID": "file-1"}})
	return f
}

func (f deliveryFixture) handle(t *testing.T) string {
	t.Helper()
	p := f.call("mail", record{"folder": "INBOX", "limit": 1, "unread": false})
	if p == nil {
		t.Fatal("mail listing denied")
	}
	id := p["messages"].([]any)[0].(record)["message_id"].(string)
	if len(id) != 64 {
		t.Fatal("expected opaque handle")
	}
	return id
}

func TestReplyAllReview(t *testing.T) {
	for _, mode := range []string{"immediate", "scheduled"} {
		t.Run(mode, func(t *testing.T) {
			grants := []string{"content", "send"}
			if mode == "scheduled" {
				grants = append(grants, "schedule")
			}
			f := startDeliveryFixture(t, grants...)
			req := record{"sender": testMailSender, "folder": "INBOX", "message_id": f.handle(t), "body": "Reviewed reply"}
			row := f.message
			save := func() { f.write("message.json", record{"Code": 1000, "Message": row}) }
			for _, headers := range []record{{"Reply-To": "a@example.invalid", "reply-to": "b@example.invalid"}, {"Reply-To": "a@example.invalid\r\nCc: b@example.invalid"}, {"Reply-To": []string{"a@example.invalid"}}} {
				row["ParsedHeaders"] = headers
				save()
				if f.call("reply_all", req) != nil {
					t.Fatal("ambiguous Reply-To accepted")
				}
			}
			delete(row, "ParsedHeaders")
			save()
			req["send_at"] = "2039-07-02T05:00:00Z"
			req["timezone"] = "UTC"
			expectedTo := []any{"reader@example.invalid"}
			expectedCC := []any{}
			stamp := float64(0)
			if mode == "immediate" {
				if f.call("reply_all", req) != nil {
					t.Fatal("schedule without grant")
				}
				delete(req, "send_at")
				delete(req, "timezone")
			} else {
				stamp = 2193195600
				row["ParsedHeaders"] = record{"Reply-To": "Fixture <reply@example.invalid>"}
				row["CCList"] = []record{{"Address": testMailSender}, {"Address": "extra@example.invalid"}}
				row["BCCList"] = []record{{"Address": "private@example.invalid"}}
				save()
				stale := f.call("reply_all", req)
				if !reflect.DeepEqual(stale["to"], []any{"reply@example.invalid", "reader@example.invalid"}) {
					t.Fatal("Reply-To expansion")
				}
				row["ParsedHeaders"] = record{"Reply-To": "changed@example.invalid"}
				save()
				req["confirmation"] = stale["confirmation"]
				if f.call("reply_all", req) != nil {
					t.Fatal("accepted changed Reply-To")
				}
				delete(req, "confirmation")
				stale = f.call("reply_all", req)
				row["CCList"] = []record{{"Address": testMailSender}, {"Address": "other@example.invalid"}}
				save()
				req["confirmation"] = stale["confirmation"]
				if f.call("reply_all", req) != nil {
					t.Fatal("accepted changed Cc")
				}
				delete(req, "confirmation")
				expectedTo = []any{"changed@example.invalid", "reader@example.invalid"}
				expectedCC = []any{"other@example.invalid"}
			}
			preview := f.call("reply_all", req)
			if preview["requires_confirmation"] != true || !reflect.DeepEqual(preview["to"], expectedTo) || !reflect.DeepEqual(preview["cc"], expectedCC) || preview["delivery_time"] != stamp || strings.Contains(string(driveJSON(preview)), "private@") {
				t.Fatal("incorrect preview", preview)
			}
			noMailMutation(t, f.dir, "draft", "send", "upload")
			req["confirmation"] = preview["confirmation"]
			sent := f.call("reply_all", req)
			if sent["sent"] != (mode == "immediate") || sent["scheduled"] != (mode == "scheduled") || sent["delivery_time"] != stamp {
				t.Fatal("unexpected delivery", sent)
			}
			draft := mailRecord(t, f.dir, "draft.request")
			msg := draft["Message"].(record)
			payload := mailRecord(t, f.dir, "send.request")
			if draft["Action"] != float64(1) || draft["ParentID"] != "m1" || len(msg["BCCList"].([]any)) != 0 || len(msg["CCList"].([]any)) != len(expectedCC) || strings.Contains(string(driveJSON(payload)), "private@") {
				t.Fatal("wrong draft headers")
			}
			if mode == "scheduled" && (msg["CCList"].([]any)[0].(record)["Address"] != "other@example.invalid" || payload["DeliveryTime"] != stamp) || mode == "immediate" && payload["DeliveryTime"] != nil {
				t.Fatal("wrong Cc or delivery time")
			}
			pkg := payload["Packages"].([]any)[0].(record)
			destinations := pkg["Addresses"].(record)
			if pkg["Type"] != float64(1) || pkg["BodyKey"] != nil || len(destinations) != len(expectedTo)+len(expectedCC) {
				t.Fatal("wrong internal package")
			}
			for _, target := range append(expectedTo, expectedCC...) {
				if destinations[target.(string)] == nil {
					t.Fatal("missing approved recipient")
				}
			}
		})
	}
}

func TestFailClosedRecipientType(t *testing.T) {
	f := startDeliveryFixture(t, "send")
	args := record{"sender": testMailSender, "recipients": []string{"to+tag@example.invalid"}, "subject": "Test", "body": "Private fixture"}
	for _, kind := range []int{0, 1, 3} {
		f.write("keys.json", record{"Code": 1000, "RecipientType": kind, "Keys": []record{}})
		if f.call("send_email", args) != nil {
			t.Fatal("ambiguous recipient accepted", kind)
		}
	}
	noMailMutation(t, f.dir, "draft", "send")
	f.write("keys.json", record{"Code": 1000, "RecipientType": 2, "Keys": []record{}})
	if f.call("send_email", args)["sent"] != true {
		t.Fatal("ordinary external recipient rejected")
	}
	pkg := mailRecord(t, f.dir, "send.request")["Packages"].([]any)[0].(record)
	body := pkg["BodyKey"].(record)
	if pkg["Type"] != float64(4) || body["Algorithm"] != "aes256" || len(fixture[[]byte](t)(base64.StdEncoding.DecodeString(body["Key"].(string)))) != 32 {
		t.Fatal("wrong external package")
	}
}

func TestEncryptedForward(t *testing.T) {
	for _, mode := range []string{"approved", "missing-grant", "damaged"} {
		t.Run(mode, func(t *testing.T) {
			grants := []string{"draft", "content"}
			if mode != "missing-grant" {
				grants = append(grants, "attachments")
			}
			f := startDeliveryFixture(t, grants...)
			f.message["BCCList"] = []record{{"Address": "private@example.invalid"}}
			f.write("message.json", record{"Code": 1000, "Message": f.message})
			args := record{"sender": testMailSender, "recipients": []string{"reader@example.invalid"}, "subject": "Forward", "body": "Hello", "folder": "INBOX", "forward_id": f.handle(t), "forward_as_message": true}
			conflict := maps.Clone(args)
			conflict["reply_id"] = args["forward_id"]
			if f.call("save_draft", conflict) != nil {
				t.Fatal("combined reply/forward accepted")
			}
			if mode != "approved" {
				if mode == "damaged" {
					f.write("attachment.json", record{"Code": 1000, "Data": "Y3JhcA=="})
				}
				if f.call("save_draft", args) != nil {
					t.Fatal("invalid EML accepted")
				}
				noMailMutation(t, f.dir, "draft", "send", "upload")
				args["forward_as_message"] = false
				if f.call("save_draft", args)["saved"] != true {
					t.Fatal("plain draft rejected")
				}
				noMailMutation(t, f.dir, "send", "upload")
				return
			}
			if f.call("save_draft", args)["saved"] != true {
				t.Fatal("EML draft rejected")
			}
			noMailMutation(t, f.dir, "send")
			raw := fixture[[]byte](t)(os.ReadFile(f.dir + "/upload.request"))
			if len(raw) < 64 || bytes.Contains(raw, []byte("note.txt")) || bytes.Contains(raw, []byte("Forwarded fixture")) {
				t.Fatal("source content exposed in upload")
			}
			reader := multipart.NewReader(bytes.NewReader(raw), string(raw[2:62]))
			data := map[string][]byte{}
			for {
				part, err := reader.NextPart()
				if err == io.EOF {
					break
				}
				if err != nil {
					t.Fatal(err)
				}
				data[part.FormName()] = fixture[[]byte](t)(io.ReadAll(part))
			}
			if string(data["Filename"]) != "forwarded.eml" || string(data["MIMEType"]) != "message/rfc822" || string(data["MessageID"]) != "draft-1" {
				t.Fatal("wrong upload metadata")
			}
			encrypted := pgp.NewPGPSplitMessage(data["KeyPackets"], data["DataPacket"]).GetPGPMessage()
			plain := fixture[*pgp.PlainMessage](t)(f.ring.Decrypt(encrypted, nil, pgp.GetUnixTime()))
			if err := f.ring.VerifyDetached(plain, pgp.NewPGPSignature(data["Signature"]), pgp.GetUnixTime()); err != nil {
				t.Fatal(err)
			}
			message := fixture[*mail.Message](t)(mail.ReadMessage(bytes.NewReader(plain.GetBinary())))
			if message.Header.Get("Subject") != "Forwarded fixture subject" || message.Header.Get("Bcc") != "" {
				t.Fatal("wrong forwarded headers")
			}
			mt, params, err := mime.ParseMediaType(message.Header.Get("Content-Type"))
			if err != nil || mt != "multipart/mixed" {
				t.Fatal("expected multipart MIME")
			}
			eml := multipart.NewReader(message.Body, params["boundary"])
			for _, want := range []struct{ name, body string }{{"", "Forwarded fixture text"}, {"note.txt", "\ufeff" + strings.Repeat("é", 12001)}} {
				p := fixture[*multipart.Part](t)(eml.NextPart())
				if p.FileName() != want.name || string(fixture[[]byte](t)(io.ReadAll(base64.NewDecoder(base64.StdEncoding, p)))) != want.body {
					t.Fatal("forwarded MIME mismatch", want.name)
				}
			}
			if _, err := eml.NextPart(); err != io.EOF {
				t.Fatal("unexpected extra MIME parts")
			}
		})
	}
}

// Retain a single MCP session while advancing two arrivals. A notification
// must identify the next sender without projecting the message or its codes.
func TestWorkerPollAndForward(t *testing.T) {
	worker := os.Getenv("VULTIMAIL_BLOOD_BIN")
	if worker == "" {
		t.Skip("native worker required")
	}
	if !filepath.IsAbs(worker) {
		t.Fatal("absolute worker path required")
	}
	f := startDeliveryFixture(t, "content", "draft")
	f.write("config.json", record{"backend": "protonlite", "protonlite": record{"uid": os.Geteuid(), "token": strings.Repeat("a", 64), "services": []string{}, "grants": []string{"draft", "content"}, "folders": []string{"INBOX"}, "senders": []string{testMailSender}}})
	ctx, cancel := context.WithTimeout(context.Background(), 10*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, worker)
	cmd.Env = []string{"CREDENTIALS_DIRECTORY=" + f.dir, "VULTIMAIL_TEST_SOCKET=" + f.dir + "/socket"}
	input := fixture[io.WriteCloser](t)(cmd.StdinPipe())
	output := bufio.NewReader(fixture[io.ReadCloser](t)(cmd.StdoutPipe()))
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	defer func() { input.Close(); cmd.Process.Kill(); cmd.Wait() }()
	enc := json.NewEncoder(input)
	id := 0
	request := func(method string, args record) record {
		t.Helper()
		req := record{"jsonrpc": "2.0", "method": method, "params": args}
		if method != "notifications/initialized" {
			id++
			req["id"] = id
		}
		if err := enc.Encode(req); err != nil {
			t.Fatal(err)
		}
		if req["id"] == nil {
			return nil
		}
		data := fixture[[]byte](t)(output.ReadBytes('\n'))
		var reply struct {
			ID     int
			Result struct {
				IsError           bool
				StructuredContent record
			}
		}
		if json.Unmarshal(data, &reply) != nil || reply.ID != id || reply.Result.IsError {
			t.Fatal("MCP call failed", id)
		}
		if args["name"] == "wait_for_verification_email" && (bytes.Contains(data, []byte("Subject")) || bytes.Contains(data, []byte("synthetic OTP")) || bytes.Contains(data, []byte("Forwarded fixture text"))) {
			t.Fatal("poll leaked message")
		}
		return reply.Result.StructuredContent
	}
	request("initialize", record{"protocolVersion": "2025-06-18"})
	request("notifications/initialized", record{})
	call := func(name string, args record) record {
		t.Helper()
		return request("tools/call", record{"name": name, "arguments": args})
	}
	f.write("messages.json", record{"Code": 1000, "Messages": []record{}})
	anchor := call("search_emails", record{})["cursor"]
	if anchor == nil {
		t.Fatal("missing cursor")
	}
	f.message["Subject"] = "synthetic OTP"
	f.write("message.json", record{"Code": 1000, "Message": f.message})
	f.write("messages.json", record{"Code": 1000, "Messages": []record{f.message, syntheticMessage(0)}})
	first := call("search_emails", record{"after_id": anchor, "limit": 1})
	if first["more_new"] != true || first["messages"].([]any)[0].(record)["From"] != "actor@example.invalid" {
		t.Fatal("first arrival missing")
	}
	notice := call("wait_for_verification_email", record{"sender": testMailSender, "after_id": first["cursor"], "timeout": 1})
	delete(notice, "warning")
	if len(notice) != 2 || notice["arrived"] != true || notice["cursor"] == nil {
		t.Fatal("arrival not confirmed")
	}
	draft := call("save_draft", record{"sender": testMailSender, "recipients": []string{"reader@example.invalid"}, "body": "Hello", "subject": "Fwd", "forward_id": notice["cursor"]})
	if draft["saved"] != true {
		t.Fatal("plain forward failed")
	}
	noMailMutation(t, f.dir, "upload", "send")
	armor := mailRecord(t, f.dir, "draft.request")["Message"].(record)["Body"].(string)
	wrapped := fixture[*pgp.PGPMessage](t)(pgp.NewPGPMessageFromArmored(armor))
	text := fixture[*pgp.PlainMessage](t)(f.ring.Decrypt(wrapped, f.ring, pgp.GetUnixTime()))
	if !bytes.Contains(text.GetBinary(), []byte("Forwarded fixture text")) {
		t.Fatal("source body missing")
	}
}

func TestScheduleRejectsUntrustedInput(t *testing.T) {
	args := record{"sender": testMailSender, "recipients": []string{"reader@example.invalid"}, "subject": "Schedule", "body": "Reviewed body", "send_at": "2039-07-02T09:00:00+04:00", "timezone": "Asia/Dubai"}
	f := startDeliveryFixture(t, "send", "content")
	for _, op := range []string{"schedule_email", "send_email"} {
		if f.call(op, args) != nil {
			t.Fatal("schedule grant bypass")
		}
	}
	noMailMutation(t, f.dir, "draft", "send")
	f = startDeliveryFixture(t, "send", "schedule")
	for i, change := range []record{
		{"timezone": "Local"}, {"timezone": "../Asia/Dubai"}, {"timezone": "UTC"},
		{"send_at": "2039-07-02T09:00:00"}, {"send_at": "2039-07-02T09:00:00.5+04:00"},
		{"send_at": "2020-07-02T09:00:00+04:00"}, {"send_at": "2039-02-29T09:00:00+04:00"},
		{"send_at": "2039-03-13T02:30:00-05:00", "timezone": "America/New_York"},
		{"send_at": "", "timezone": ""}, {"zone_offset_seconds": 14400}, {"now_ms": 1}, {"recipients": []string{}}, {"body": ""}, {"confirmation": false},
	} {
		bad := maps.Clone(args)
		maps.Copy(bad, change)
		if f.call("schedule_email", bad) != nil {
			t.Fatalf("untrusted schedule input %d accepted", i)
		}
	}
	noMailMutation(t, f.dir, "draft", "send")
}

func TestInternalSignedInvitation(t *testing.T) {
	f := startDeliveryFixture(t, "send")
	const to = "reader@example.invalid"
	args := record{"sender": testMailSender, "recipients": []string{to}, "subject": "Calendar reply", "body": "Reply", "invitation": "METHOD:REQUEST"}
	if f.call("send_email", args) != nil {
		t.Fatal("malformed invitation accepted")
	}
	noMailMutation(t, f.dir, "send", "draft", "upload")
	args["invitation"] = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nMETHOD:REPLY\r\nEND:VCALENDAR\r\n"
	if f.call("send_email", args)["sent"] != true {
		t.Fatal("signed calendar reply rejected")
	}
	raw := fixture[[]byte](t)(os.ReadFile(f.dir + "/upload.request"))
	for _, part := range []string{"KeyPackets", "DataPacket", "Signature", "reply.ics", "draft-1"} {
		if !bytes.Contains(raw, []byte(part)) {
			t.Fatal("missing upload field", part)
		}
	}
	if bytes.Contains(raw, []byte("BEGIN:VCALENDAR")) {
		t.Fatal("plaintext calendar")
	}
	pkg := mailRecord(t, f.dir, "send.request")["Packages"].([]any)[0].(record)
	target := pkg["Addresses"].(record)[to].(record)
	if pkg["Type"] != float64(1) || pkg["BodyKey"] != nil || target["BodyKeyPacket"] == nil || target["AttachmentKeyPackets"].(record)["file-1"] == nil {
		t.Fatal("unwrapped internal invitation")
	}
}
