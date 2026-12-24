//go:build vmfixture

package main

import (
	"encoding/json"
	"maps"
	"os"
	"testing"
)

func TestPlainReplyWithoutContent(t *testing.T) {
	const sender = "fixture@example.invalid"
	for grant, op := range map[string]string{"draft": "save_draft", "send": "send_email"} {
		t.Run(grant, func(t *testing.T) {
			dir, write, call := startDriveFixture(t, record{"grants": []string{grant}, "senders": []string{sender}, "folders": []string{"INBOX", "Sent"}})
			write("draft.json", record{"Code": 1000, "Message": record{"ID": "draft-1"}})
			write("send.json", record{"Code": 1000, "Sent": record{"ID": "sent-1"}})
			write("keys.json", record{"Code": 1000, "RecipientType": 2, "Keys": []record{}})
			message := record{"ID": "m1", "Time": 1735689600, "Subject": "fixture", "Sender": record{"Address": "author@example.invalid"}, "Unread": 1, "AddressID": "addr", "LabelIDs": []string{"0"}}
			write("messages.json", record{"Code": 1000, "Messages": []record{message}})
			message["Attachments"] = []record{{"ID": "attachment-1", "Name": "private.txt"}}
			message["Body"] = "Unopenable private body"
			write("message.json", record{"Code": 1000, "Message": message})
			page := call("mail", record{"folder": "INBOX", "limit": 1, "unread": false})
			if page == nil {
				t.Fatal("missing listing")
			}
			id := page["messages"].([]any)[0].(record)["message_id"]
			if id == nil {
				t.Fatal("missing parent handle")
			}
			if call("read_email", record{"folder": "INBOX", "message_id": id}) != nil || call("download_attachment", record{"folder": "INBOX", "message_id": id, "number": 1}) != nil {
				t.Fatal("reply grant enabled content")
			}
			params := record{"sender": sender, "recipients": []string{"author@example.invalid"}, "body": "private response", "subject": "Re: fixture", "folder": "INBOX", "reply_id": id}
			for _, change := range []record{{"folder": "Sent"}, {"reply_id": "", "forward_id": id}, {"reply_id": "", "forward_id": id, "forward_as_message": true}, {"forward_id": id}} {
				bad := maps.Clone(params)
				maps.Copy(bad, change)
				if call(op, bad) != nil {
					t.Fatal("invalid source accepted")
				}
			}
			message["LabelIDs"] = []string{"7"}
			write("message.json", record{"Code": 1000, "Message": message})
			if call(op, params) != nil {
				t.Fatal("moved parent accepted")
			}
			if _, err := os.Stat(dir + "/draft.request"); !os.IsNotExist(err) {
				t.Fatal("unexpected draft mutation")
			}
			message["LabelIDs"] = []string{"0"}
			write("message.json", record{"Code": 1000, "Message": message})
			if call(op, params) == nil {
				t.Fatal("plain reply denied")
			}
			var draft record
			if json.Unmarshal(fixture[[]byte](t)(os.ReadFile(dir+"/draft.request")), &draft) != nil || draft["ParentID"] != "m1" || draft["Action"] != float64(0) {
				t.Fatal("wrong reply metadata")
			}
		})
	}
}
