//go:build vmfixture

package main

import (
	"encoding/base64"
	"testing"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// Only the selected attachment may be decrypted under this grant.
func TestAttachmentOnly(t *testing.T) {
	scope := record{"grants": []string{"attachments"}, "folders": []string{"INBOX", "Sent"}}
	_, write, call := startContactFixture(t, scope, func(write func(string, record), ring *pgp.KeyRing) {
		encrypted := fixture[*pgp.PGPMessage](t)(ring.Encrypt(pgp.NewPlainMessageFromString("example text"), nil))
		split := fixture[*pgp.PGPSplitMessage](t)(encrypted.SplitMessage())
		write("attachment.json", record{"Code": 1000, "Data": split.GetBinaryDataPacket()})
		file := record{"ID": "attachment-1", "Name": "note.txt", "MIMEType": "text/plain", "Size": 12, "KeyPackets": split.GetBinaryKeyPacket()}
		message := record{"ID": "m1", "Time": 1735689600, "Subject": "fixture", "Sender": record{"Address": "author@example.invalid"}, "Unread": 1, "AddressID": "addr", "LabelIDs": []string{"0"}}
		write("messages.json", record{"Code": 1000, "Messages": []record{message}})
		message["Attachments"] = []record{file,
			{"ID": "attachment-1", "Name": "note.TXT", "MIMEType": "application/octet-stream", "KeyPackets": split.GetBinaryKeyPacket()},
			{"ID": "attachment-1", "Name": "note.txt", "MIMEType": "image/png", "KeyPackets": split.GetBinaryKeyPacket()},
		}
		message["Body"] = driveWrap(ring, []byte("unapproved body"), nil)
		write("message.json", record{"Code": 1000, "Message": message})
	})
	page := call("mail", record{"folder": "INBOX", "limit": 1, "unread": false})
	if page == nil {
		t.Fatal("missing mail listing")
	}
	id := page["messages"].([]any)[0].(record)["message_id"]
	if id == nil {
		t.Fatal("missing mail handle")
	}
	req := record{"folder": "INBOX", "message_id": id}
	if call("read_email", req) != nil {
		t.Fatal("mail body readable")
	}
	req["number"] = 1
	if call("read_attachment", req)["body"] != "example text" || call("download_attachment", req)["base64"] != base64.StdEncoding.EncodeToString([]byte("example text")) {
		t.Fatal("attachment unavailable")
	}
	req["number"] = 2
	if call("read_attachment", req)["body"] != "example text" {
		t.Fatal("generic .TXT denied")
	}
	req["number"] = 3
	if call("read_attachment", req)["attachment_error"] != "unsupported" {
		t.Fatal("explicit binary type ignored")
	}
	req["number"] = 1
	req["folder"] = "Sent"
	if call("read_attachment", req) != nil {
		t.Fatal("wrong folder accepted")
	}
	req["folder"] = "INBOX"
	req["path"] = "notes.txt"
	if call("save_attachment", req) != nil {
		t.Fatal("upload without approval")
	}
	delete(req, "path")
	write("message.json", record{"Code": 1000, "Message": record{"ID": "m1", "LabelIDs": []string{"7"}}})
	if call("read_attachment", req) != nil {
		t.Fatal("moved message accepted")
	}
}
