//go:build vmfixture

package main

import (
	"encoding/json"
	"maps"
	"os"
	"strings"
	"testing"
)

func TestFilterReview(t *testing.T) {
	dir, write, call := startDriveFixture(t, record{"grants": []string{"content", "folders", "filters", "organize"}})
	const sender = "fixture@example.invalid"
	rule := record{"ID": "rule-one", "Name": "Original", "Priority": 1, "Status": 1, "Version": 2, "Sieve": "stop;"}
	write("filters.json", record{"Code": 1000, "Filters": []record{{"ID": "rule-two", "Name": "Other", "Priority": 2, "Status": 0, "Version": 2, "Sieve": "stop;"}, rule}})
	write("labels.json", record{"Code": 1000, "Labels": []any{}})
	folder := func(id string) {
		write("folders.json", record{"Code": 1000, "Labels": []record{{"Name": "Filed", "ID": id, "Type": 3}}})
	}
	folder("folder-id")
	write("filter_check.json", record{"Code": 1000, "Issues": []any{}})
	write("filter_create.json", record{"Code": 1000, "Filter": record{"ID": "created", "Name": "Route", "Priority": 1, "Status": 1, "Version": 2, "Sieve": "stop;"}})
	list := call("list_filters", record{"limit": 1, "offset": 0})
	if list["more"] != true || list["filters"].([]any)[0].(record)["name"] != "Original" || strings.Contains(string(driveJSON(list)), "rule-one") {
		t.Fatal(list)
	}
	args := record{"name": "Route", "field": "sender", "value": sender, "destination": "Folders/Filed", "enabled": true}
	pattern := maps.Clone(args)
	pattern["value"] = "receipts+*@example.invalid, billing@example.invalid"
	pattern["enabled"] = false
	plan := call("save_filter", pattern)
	if plan["requires_confirmation"] != true || !strings.Contains(plan["after"].(record)["sieve"].(string), `anyof (address :matches "From" "receipts+*@example.invalid", address :is "From" "billing@example.invalid")`) {
		t.Fatal("missing wildcard and exact OR preview", plan)
	}
	noMailMutation(t, dir, "filter_check", "filter_create")
	preview := call("save_filter", args)
	if preview["requires_confirmation"] != true {
		t.Fatal(preview)
	}
	args["confirmation"] = preview["confirmation"]
	folder("moved")
	if call("save_filter", args) != nil {
		t.Fatal("stale destination")
	}
	if _, err := os.Stat(dir + "/filter_check.request"); !os.IsNotExist(err) {
		t.Fatal("applied stale approval")
	}
	folder("folder-id")
	delete(args, "confirmation")
	earlier := maps.Clone(args)
	earlier["name"] = "Older route"
	earlier["confirmation"] = call("save_filter", earlier)["confirmation"]
	if earlier["confirmation"] == nil {
		t.Fatal("missing older preview")
	}
	preview = call("save_filter", args)
	stale := call("save_filter", earlier)
	noMailMutation(t, dir, "filter_check", "filter_create")
	args["confirmation"] = preview["confirmation"]
	if r := call("save_filter", args); r["saved"] != true {
		t.Fatal(r)
	}
	if stale["write_error"] != "filter-confirmation" {
		t.Fatal("missing stale confirmation diagnosis")
	}
	var created record
	if json.Unmarshal(fixture[[]byte](t)(os.ReadFile(dir+"/filter_create.request")), &created) != nil || created["Sieve"] != preview["after"].(record)["sieve"] {
		t.Fatal("different script")
	}
	if call("save_filter", args) != nil {
		t.Fatal("replay")
	}
	write("messages.json", record{"Code": 1000, "Total": 1, "Messages": []record{{"ID": "m1", "Sender": record{"Address": sender}, "Subject": "Synthetic", "Time": 1735689600, "Unread": 1, "LabelIDs": []string{"0"}}}})
	write("filter_backfill.json", record{"Code": 1000})
	scan := record{"field": "sender", "value": sender, "destination": "Folders/Filed", "folder": "INBOX", "page": 0, "limit": 25}
	if r := call("preview_filter_matches", scan); r["count_on_page"] != float64(1) {
		t.Fatal(r)
	}
	scan["confirmation"] = call("backfill_filter", scan)["confirmation"]
	if r := call("backfill_filter", scan); r["complete"] != true {
		t.Fatal(r)
	}
	delete(scan, "confirmation")
	scan["value"] = pattern["value"]
	for address, want := range map[string]float64{
		"Receipts+ABC@example.invalid": 1, "billing@example.invalid": 1,
		"failed-payments+ABC@example.invalid": 0, "receipts+ABC@sub.example.invalid": 0,
	} {
		write("messages.json", record{"Code": 1000, "Total": 1, "Messages": []record{{"ID": "m1", "Sender": record{"Address": address}, "Subject": "Synthetic", "Time": 1735689600, "Unread": 1, "LabelIDs": []string{"0"}}}})
		if got := call("preview_filter_matches", scan); got["count_on_page"] != want {
			t.Fatal("unexpected match", address, got)
		}
	}
}
func TestDraftAndScheduleReview(t *testing.T) {
	const sender = "fixture@example.invalid"
	for _, schedule := range []bool{false, true} {
		grants := []string{"draft"}
		if schedule {
			grants = []string{"send", "schedule"}
		}
		dir, write, call := startDriveFixture(t, record{"grants": grants, "senders": []string{sender}})
		write("draft.json", record{"Code": 1000, "Message": record{"ID": "draft-1"}})
		write("send.json", record{"Code": 1000, "Sent": record{"ID": "sent-1"}})
		write("keys.json", record{"Code": 1000, "RecipientType": 2, "Keys": []record{}})
		params := record{"sender": sender, "recipients": []string{"to+tag@example.invalid"}, "body": "Private fixture text ☃", "subject": "Synthetic subject"}
		if schedule {
			params["send_at"] = "2039-07-02T09:00:00+04:00"
			params["timezone"] = "Asia/Dubai"
			for _, change := range []record{{"body": "changed"}, {"recipients": []string{"other@example.invalid"}}, {"timezone": "UTC", "send_at": "2039-07-02T05:00:00Z"}} {
				review := call("schedule_email", params)
				if review["requires_confirmation"] != true || review["delivery_time"] != float64(2193195600) || review["cancellation_available_in_mcp"] != false {
					t.Fatal(review)
				}
				altered := maps.Clone(params)
				maps.Copy(altered, change)
				altered["confirmation"] = review["confirmation"]
				if call("schedule_email", altered) != nil {
					t.Fatal("changed schedule accepted")
				}
				original := maps.Clone(params)
				original["confirmation"] = review["confirmation"]
				if call("schedule_email", original) != nil {
					t.Fatal("replayed denied approval")
				}
			}
			params["confirmation"] = call("schedule_email", params)["confirmation"]
			if r := call("schedule_email", params); r == nil {
				t.Fatal("schedule rejected")
			}
			data := fixture[[]byte](t)(os.ReadFile(dir + "/send.request"))
			if !strings.Contains(string(data), "2193195600") {
				t.Fatal("wrong delivery time")
			}
		} else {
			for _, change := range []record{{"sender": "other@example.invalid"}, {"subject": "bad\nCc: bad@example.invalid"}, {"recipients": []string{sender, strings.ToUpper(sender)}}} {
				bad := maps.Clone(params)
				maps.Copy(bad, change)
				if call("save_draft", bad) != nil {
					t.Fatal("unsafe draft")
				}
			}
			if call("send_email", params) != nil {
				t.Fatal("draft permission leaked")
			}
			if r := call("save_draft", params); r["saved"] != true {
				t.Fatal(r)
			}
			if _, err := os.Stat(dir + "/send.request"); !os.IsNotExist(err) {
				t.Fatal("sent draft")
			}
		}
		text := string(fixture[[]byte](t)(os.ReadFile(dir + "/draft.request")))
		if !strings.Contains(text, "BEGIN PGP MESSAGE") || strings.Contains(text, "Private fixture text") {
			t.Fatal("unencrypted body")
		}
	}
}

func TestFolderReadback(t *testing.T) {
	dir, write, call := startDriveFixture(t, record{"grants": []string{"folders"}})
	empty := record{"Code": 1000, "Labels": []any{}}
	write("folders.json", empty)
	write("labels.json", empty)
	for _, step := range []struct{ operation, table, name, previous string }{
		{"label_create", "created_folders", "Team", ""},
		{"label_update", "renamed_folders", "Team Archive", "Folders/Team"},
	} {
		write(step.operation+".json", record{"Code": 1000})
		write(step.table+".json", record{"Code": 1000, "Labels": []record{{"ID": "project-id", "Name": step.name, "Type": 3}}})
		args := record{"name": "Folders/" + step.name}
		if step.previous != "" {
			args["previous_name"] = step.previous
			if call("save_folder", record{"name": "Folders/team", "previous_name": step.previous}) != nil {
				t.Fatal("allowed case collision")
			}
		}
		if got := call("save_folder", args); got["folder"] != args["name"] {
			t.Fatal(step.operation, got)
		}
		var payload record
		if json.Unmarshal(fixture[[]byte](t)(os.ReadFile(dir+"/"+step.operation+".request")), &payload) != nil || payload["Name"] != step.name {
			t.Fatal(payload)
		}
		if step.previous == "" && payload["Type"] != float64(3) || step.previous != "" && len(payload) != 1 {
			t.Fatal(payload)
		}
	}
}
