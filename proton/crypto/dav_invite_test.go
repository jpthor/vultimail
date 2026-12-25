//go:build vmfixture

package main

import (
	"crypto/ed25519"
	"encoding/hex"
	"fmt"
	"path/filepath"
	"strings"
	"testing"
	"time"
)

func TestDAVInvite(t *testing.T) {
	const sender = "fixture@example.invalid"
	const origin = "https://family.example.invalid"
	const address = "Recipient@example.invalid"
	dir, write, call := startDriveFixture(t, record{"grants": []string{"send"}, "senders": []string{sender}})
	preview := func() record { return call("dav_invitation_info", record{"sender": sender}) }
	if preview()["enabled"] != false {
		t.Fatal("unexpected enabled")
	}
	if call("invite_dav_member", record{"sender": sender, "address": address})["request_error"] != "dav-disabled" {
		t.Fatal("missing disabled invitation diagnostic")
	}
	for _, url := range []string{"http://host", "https://host:65536", "https://host:0", "https://host/path", "https://x@host", "https://host#x"} {
		write("dav-invitations.json", record{"sender": sender, "origin": url})
		if preview() != nil {
			t.Fatal("unsafe origin")
		}
	}
	write("dav-invitations.json", record{"sender": sender, "origin": origin})
	info := preview()
	if info["enabled"] != true || info["origin"] != origin || !strings.Contains(info["body"].(string), origin+"/") {
		t.Fatal("missing preview")
	}
	public := fixture[[]byte](t)(hex.DecodeString(info["public_key"].(string)))
	invite := func(recipient string) record {
		return call("invite_dav_member", record{"sender": sender, "address": recipient})
	}
	if invite(sender) != nil || invite("x@evil.invalid\ny") != nil {
		t.Fatal("unsafe destination")
	}
	write("keys.json", record{"Code": 1000, "RecipientType": 2, "Keys": []string{}})
	write("draft.json", record{"Code": 1000, "Message": record{"ID": "invite-draft"}})
	write("send.json", record{"Code": 1000, "Sent": record{"ID": "invite-sent"}})
	result := invite(address)
	if result["sent"] != true || len(result) != 2 || invite(strings.ToLower(address))["status"] != "already_invited" {
		t.Fatal("reservation or send")
	}
	issued := int64(result["expires"].(float64)) - 86400
	headers := record{"In-Reply-To": "<id@test>"}
	reply := record{"ID": "m1", "Sender": record{"Address": strings.ToLower(address)}, "ToList": []record{{"Address": sender}}, "Time": time.Now().Unix(), "LabelIDs": []string{"0"}, "Unread": 1, "ParsedHeaders": headers}
	write("messages.json", record{"Code": 1000, "Messages": []record{reply}})
	write("invite-original.json", record{"Code": 1000, "Message": record{"ID": "invite-sent", "Sender": record{"Address": sender}, "ToList": []record{{"Address": address}}, "ParsedHeaders": record{"Message-ID": []string{"id@test"}}}})
	rows := call("mail", record{"folder": "INBOX", "limit": 1, "unread": false, "query": ""})
	if rows == nil {
		t.Fatal("metadata")
	}
	token := rows["messages"].([]any)[0].(record)["message_id"]
	verify := func() record {
		write("message.json", record{"Code": 1000, "Message": reply})
		return call("verify_dav_reply", record{"sender": sender, "message_id": token})
	}
	for k, v := range map[string]string{"X-Autoreply": "yes", "Auto-Submitted": "auto-replied", "List-ID": "x", "in-reply-to": "<wrong@test>", "Precedence": "bulk", "Return-Path": "<>"} {
		headers[k] = v
		if verify()["verified"] != false {
			t.Fatal("indirect reply", k)
		}
		delete(headers, k)
	}
	reply["CCList"] = []record{{"Address": "third@example.invalid"}}
	if verify()["verified"] != false {
		t.Fatal("cc reply")
	}
	delete(reply, "CCList")
	if verify()["account"] != "family-test" {
		t.Fatal("missing receipt")
	}
	path := filepath.Join(dir, "invite-proof")
	proof := string(readPrivate(path))
	parts := strings.Split(proof, ".")
	if len(parts) != 2 {
		t.Fatal("malformed proof")
	}
	data := fixture[[]byte](t)(hex.DecodeString(parts[0]))
	signature := fixture[[]byte](t)(hex.DecodeString(parts[1]))
	if !ed25519.Verify(public, data, signature) || string(data) != fmt.Sprintf(`["vultidav-join-v1","%s","%s","%s",%d]`, origin, sender, address, issued) {
		t.Fatal("incorrect proof")
	}
	if verify()["verified"] != true || string(readPrivate(path)) != proof {
		t.Fatal("receipt changed")
	}
	write("send.json", record{"Code": 4000})
	if invite("failed@example.invalid") != nil || invite("failed@example.invalid")["status"] != "already_invited" {
		t.Fatal("ambiguous send replayed")
	}
}
