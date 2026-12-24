//go:build vmfixture

package main

import (
	"os"
	"strings"
	"testing"
)

func TestMailWorkflows(t *testing.T) {
	dir, write, call := startDriveFixture(t, record{"grants": []string{"content", "empty_trash", "empty_spam"}, "folders": []string{"INBOX", "Sent", "Trash", "Spam"}})
	row := record{"ID": "m1", "LabelIDs": []string{"0", "3", "4"}, "Sender": record{"Address": "user@example.invalid"}, "ConversationID": "thread1", "Subject": "Hello world", "Time": 123, "NumAttachments": 1, "BCCList": []record{{"Address": "hidden@example.invalid"}}}
	page := record{"Code": 1000, "Total": 1, "Messages": []record{row}}
	write("messages.json", page)
	result := call("search_mail_headers", record{"folder": "INBOX", "recipient": "hidden@example.invalid", "subject": "Hello world", "limit": 5, "page": 0, "attachments": "with"})
	if result == nil || strings.Contains(string(driveJSON(result)), "hidden@") {
		t.Fatal(result)
	}
	thread := result["messages"].([]any)[0].(map[string]any)["conversation_id"]
	row["ID"] = "m2"
	row["LabelIDs"] = []string{"7"}
	write("sent.json", page)
	reply := call("read_mail_thread", record{"folder": "INBOX", "conversation_id": thread, "limit": 5, "page": 0})
	if reply == nil || len(reply["messages"].([]any)) != 2 {
		t.Fatal(reply)
	}
	preview := func() any {
		p := call("empty_trash", record{"confirmation": ""})
		if p["eligible"] != float64(1) || p["preview"] == "" {
			t.Fatal(p)
		}
		return p["preview"]
	}
	token := preview()
	row["LabelIDs"] = []string{"3", "4"}
	write("messages.json", page)
	for _, op := range []string{"empty_spam", "empty_trash"} {
		if call(op, record{"confirmation": token}) != nil {
			t.Fatal("accepted stale or misdirected approval")
		}
	}
	if _, err := os.Stat(dir + "/cleanup.request"); !os.IsNotExist(err) {
		t.Fatal("unexpected cleanup")
	}
	write("cleanup.json", record{"Code": 1001, "Responses": []record{{"Response": record{"Code": 1000}}}})
	write("post_cleanup.json", record{"Code": 1000, "Total": 0, "Messages": []any{}})
	token = preview()
	if r := call("empty_trash", record{"confirmation": token}); r["removed"] != float64(1) {
		t.Fatal(r)
	}
	body, err := os.ReadFile(dir + "/cleanup.request")
	if err != nil || string(body) != "{\"IDs\":[\"m2\"],\"CurrentLabelID\":\"3\"}" {
		t.Fatal(string(body), err)
	}
	if err := os.Remove(dir + "/cleanup.request"); err != nil {
		t.Fatal(err)
	}
	if call("empty_trash", record{"confirmation": token}) != nil {
		t.Fatal("replayed approval")
	}
}
