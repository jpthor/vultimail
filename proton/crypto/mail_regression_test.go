//go:build vmfixture

package main

import (
	"encoding/json"
	"maps"
	"os"
	"reflect"
	"strconv"
	"strings"
	"testing"
)

func mailRecord(t *testing.T, dir, name string) record {
	t.Helper()
	raw := fixture[[]byte](t)(os.ReadFile(dir + "/" + name))
	var row record
	if err := json.Unmarshal(raw, &row); err != nil {
		t.Fatalf("invalid fixture %s: %v", name, err)
	}
	return row
}

func noMailMutation(t *testing.T, dir string, operations ...string) {
	t.Helper()
	for _, op := range operations {
		if _, err := os.Stat(dir + "/" + op + ".request"); !os.IsNotExist(err) {
			t.Fatalf("unexpected %s request", op)
		}
	}
}

func TestFilterLifecycle(t *testing.T) {
	for _, tc := range []string{"disabled", "still-active", "replace-delete", "reorder", "failed-check", "unapproved"} {
		t.Run(tc, func(t *testing.T) {
			grants := []string{"filters"}
			if tc == "unapproved" {
				grants = []string{"content"}
			}
			dir, write, call := startDriveFixture(t, record{"grants": grants})
			first := record{"ID": "rule-one", "Name": "Original", "Priority": 1, "Status": 1, "Version": 2, "Sieve": "stop;"}
			second := record{"ID": "rule-two", "Name": "Other", "Priority": 2, "Status": 0, "Version": 2, "Sieve": "stop;"}
			write("filters.json", record{"Code": 1000, "Filters": []record{second, first}})
			write("folders.json", record{"Code": 1000, "Labels": []record{{"Name": "Filed", "ID": "folder-id", "Type": 3}}})
			write("labels.json", record{"Code": 1000, "Labels": []record{}})
			write("filter_check.json", record{"Code": 1000, "Issues": []string{}})
			for _, path := range []string{"delete", "disable", "enable", "order"} {
				write("filter_"+path+".json", record{"Code": 1000})
			}
			save := record{"name": "Route", "field": "sender", "value": "fixture@example.invalid", "destination": "Folders/Filed", "enabled": true}
			confirm := func(op string, args record) record {
				t.Helper()
				preview := call(op, args)
				if preview["requires_confirmation"] != true || preview["confirmation"] == nil {
					t.Fatal("no review", op)
				}
				approved := maps.Clone(args)
				approved["confirmation"] = preview["confirmation"]
				result := call(op, approved)
				if call(op, approved) != nil {
					t.Fatal("approval replay", op)
				}
				return result
			}
			list := call("list_filters", record{})
			if tc == "unapproved" {
				if list != nil || call("save_filter", save) != nil {
					t.Fatal("filters without grant")
				}
				return
			}
			rules := list["filters"].([]any)
			a, b := rules[0].(record)["filter_id"], rules[1].(record)["filter_id"]
			switch tc {
			case "disabled", "still-active":
				save["enabled"] = false
				preview := call("save_filter", save)
				save["confirmation"] = preview["confirmation"]
				noMailMutation(t, dir, "filter_create", "filter_disable", "filter_update")
				stage := record{"ID": "staged", "Name": "Route", "Priority": 3, "Status": 1, "Version": 2, "Sieve": "if false { keep; }"}
				write("filter_create.json", record{"Code": 1000, "Filter": stage})
				if tc == "disabled" {
					stage["Status"] = 0
				}
				write("filters_paused.json", record{"Code": 1000, "Filters": []record{first, second, stage}})
				stage["Sieve"] = preview["after"].(record)["sieve"]
				write("filter_update.json", record{"Code": 1000, "Filter": stage})
				got := call("save_filter", save)
				if mailRecord(t, dir, "filter_create.request")["Sieve"] != "if false { keep; }" {
					t.Fatal("created active routing script")
				}
				if _, err := os.Stat(dir + "/filter_disable.request"); err != nil {
					t.Fatal(err)
				}
				if tc == "still-active" {
					noMailMutation(t, dir, "filter_update")
					if got["write_error"] != "filter-state" {
						t.Fatal(got)
					}
				} else if got["saved"] != true || got["filter"].(record)["enabled"] != false || mailRecord(t, dir, "filter_update.request")["Sieve"] != stage["Sieve"] {
					t.Fatal(got)
				}
				if call("save_filter", save) != nil {
					t.Fatal("replay")
				}
			case "replace-delete":
				save["filter_id"] = a
				replacement := maps.Clone(first)
				replacement["Name"] = "Route"
				write("filter_update.json", record{"Code": 1000, "Filter": replacement})
				if confirm("save_filter", save)["saved"] != true {
					t.Fatal("replacement rejected")
				}
				changed := mailRecord(t, dir, "filter_update.request")
				if changed["Name"] != "Route" || changed["Sieve"] != mailRecord(t, dir, "filter_check.request")["Sieve"] {
					t.Fatal("replacement diverged from checked Sieve")
				}
				replacement["Sieve"] = changed["Sieve"]
				write("filters.json", record{"Code": 1000, "Filters": []record{second, replacement}})
				if confirm("delete_filter", record{"filter_id": a})["deleted"] != true {
					t.Fatal("deletion rejected")
				}
				if _, err := os.Stat(dir + "/filter_delete.request"); err != nil {
					t.Fatal(err)
				}
			case "failed-check":
				save["confirmation"] = call("save_filter", save)["confirmation"]
				write("filters.json", record{"Code": 1000, "Filters": []record{second}})
				if call("save_filter", save) != nil {
					t.Fatal("stale approval accepted")
				}
				noMailMutation(t, dir, "filter_check", "filter_create")
				delete(save, "confirmation")
				write("filter_check.json", record{"Code": 1000, "Issues": []string{"invalid"}})
				if confirm("save_filter", save) != nil {
					t.Fatal("invalid script accepted")
				}
				if _, err := os.Stat(dir + "/filter_check.request"); err != nil {
					t.Fatal(err)
				}
				noMailMutation(t, dir, "filter_create")
			case "reorder":
				for _, step := range []struct {
					action, file string
					id           any
				}{{"pause", "disable", a}, {"resume", "enable", b}} {
					if confirm("manage_filter", record{"action": step.action, "filter_id": step.id, "order": nil})["updated"] != true {
						t.Fatal(step.action)
					}
					if _, err := os.Stat(dir + "/filter_" + step.file + ".request"); err != nil {
						t.Fatal(err)
					}
				}
				for _, bad := range [][]any{{a, a}, {a}, {a, b}, {b, "raw"}} {
					if call("manage_filter", record{"action": "reorder", "order": bad}) != nil {
						t.Fatal("invalid permutation accepted")
					}
				}
				noMailMutation(t, dir, "filter_order")
				if confirm("manage_filter", record{"action": "reorder", "order": []any{b, a}})["updated"] != true {
					t.Fatal("reorder rejected")
				}
				if !reflect.DeepEqual(mailRecord(t, dir, "filter_order.request"), record{"FilterIDs": []any{"rule-two", "rule-one"}}) {
					t.Fatal("wrong filter order")
				}
			}
		})
	}
}

func syntheticMessage(n int) record {
	return record{"ID": "m" + strconv.Itoa(n), "Sender": record{"Address": "actor@example.invalid"}, "Time": 1735689600 + n, "Subject": "Subject " + strconv.Itoa(n), "Unread": 1, "LabelIDs": []string{"0"}}
}

func TestMailSearchMatchesBeyondDisplayLimit(t *testing.T) {
	_, write, call := startDriveFixture(t, record{"grants": []string{"content"}})
	message := syntheticMessage(1)
	prefix := strings.Repeat("ä", 400)
	message["Subject"] = prefix + "Straße"
	write("messages.json", record{"Code": 1000, "Messages": []record{message}})
	for _, full := range []bool{false, true} {
		result := call("mail", record{"folder": "INBOX", "limit": 10, "unread": false, "query": "STRASSE", "full_text": full})
		items, ok := result["messages"].([]any)
		if !ok || len(items) != 1 || items[0].(record)["Subject"] != prefix {
			t.Fatalf("subject match or display limit failed (full text %t)", full)
		}
	}
}

func TestMailArrivalContinuation(t *testing.T) {
	_, write, call := startDriveFixture(t, record{"grants": []string{"content"}, "folders": []string{"INBOX", "Archive"}, "blocked_senders": []string{"blocked@example.invalid"}})
	page := func(fields record) record {
		args := record{"folder": "INBOX", "limit": 10, "unread": false}
		maps.Copy(args, fields)
		return call("mail", args)
	}
	write("messages.json", record{"Code": 1000, "Messages": []record{}})
	empty := page(nil)["cursor"]
	if empty == nil {
		t.Fatal("empty inbox lacks anchor")
	}
	rows := []record{syntheticMessage(3), syntheticMessage(2), syntheticMessage(1), syntheticMessage(0)}
	rows[0]["Sender"] = record{"Address": "blocked@example.invalid"}
	write("messages.json", record{"Code": 1000, "Messages": rows})
	first := page(record{"after_id": empty, "limit": 2})
	items := first["messages"].([]any)
	if len(items) != 2 || items[0].(record)["Subject"] != "Subject 0" || items[1].(record)["Subject"] != "Subject 1" || first["more_new"] != true {
		t.Fatal("arrival order or continuation incorrect")
	}
	last := page(record{"after_id": first["cursor"]})
	items = last["messages"].([]any)
	if len(items) != 1 || items[0].(record)["Subject"] != "Subject 2" || strings.Contains(string(driveJSON(last)), "blocked@") {
		t.Fatal("unexpected final page")
	}
	if got := page(record{"after_id": last["cursor"]}); len(got["messages"].([]any)) != 0 {
		t.Fatal("replayed arrivals")
	}
	if call("read_email", record{"folder": "INBOX", "message_id": last["cursor"]}) != nil {
		t.Fatal("cursor used as read handle")
	}
	for _, args := range []record{{"after_id": "raw"}, {"after_id": last["cursor"], "folder": "Archive"}, {"page": 1001}, {"offset": 100}, {"full_text": true, "query": ""}} {
		if page(args) != nil {
			t.Fatal("invalid arrival request")
		}
	}
	write("messages.json", record{"Code": 1000, "Messages": rows[1:]})
	if page(record{"after_id": last["cursor"]}) != nil {
		t.Fatal("missing anchor accepted")
	}
	if page(record{"limit": 1})["next_offset"] != float64(1) || page(record{"offset": 1})["messages"].([]any)[0].(record)["Subject"] != "Subject 1" {
		t.Fatal("page offsets")
	}
	rows = nil
	for i := 100; i > 0; i-- {
		rows = append(rows, syntheticMessage(i))
	}
	write("messages.json", record{"Code": 1000, "Messages": rows})
	if page(record{"after_id": empty}) != nil || page(nil)["more_pages"] != true {
		t.Fatal("lost full-page boundary")
	}
}

func TestMailMutationRechecksSource(t *testing.T) {
	_, write, call := startDriveFixture(t, record{"grants": []string{"organize"}, "blocked_senders": []string{"blocked@example.invalid"}})
	row := syntheticMessage(1)
	write("messages.json", record{"Code": 1000, "Messages": []record{row}})
	token := call("mail", record{"folder": "INBOX", "limit": 1, "unread": false})["messages"].([]any)[0].(record)["message_id"]
	args := record{"folder": "INBOX", "message_id": token, "action": "read"}
	write("read.json", record{"Code": 1000})
	for _, change := range []record{{"ID": "other"}, {"Sender": record{"Address": "blocked@example.invalid"}}, {"LabelIDs": []string{"4"}}} {
		changed := maps.Clone(row)
		maps.Copy(changed, change)
		write("message.json", record{"Code": 1000, "Message": changed})
		if call("organize_email", args) != nil {
			t.Fatal("stale message accepted")
		}
	}
	write("message.json", record{"Code": 1000, "Message": row})
	for _, responses := range [][]record{{}, {{"ID": "m1", "Response": record{"Code": 4000}}}, {{"ID": "other", "Response": record{"Code": 1000}}}} {
		write("read.json", record{"Code": 1001, "Responses": responses})
		if call("organize_email", args) != nil {
			t.Fatal("wrong per-item acknowledgement accepted")
		}
	}
	for _, action := range []string{"read", "unread", "flag", "unflag"} {
		args["action"] = action
		write(action+".json", record{"Code": 1001, "Responses": []record{{"ID": "m1", "Response": record{"Code": 1000}}}})
		if call("organize_email", args)["accepted"] != true {
			t.Fatal("valid action rejected", action)
		}
	}
}

func TestScopedEncryptedSearch(t *testing.T) {
	_, write, call := startDriveFixture(t, record{"calendar_id": "fixture-calendar", "grants": []string{"content"}, "folders": []string{"INBOX", "Archive"}}, func(dir string) {
		t.Setenv("VM_RECORD_FIXTURE", dir)
		TestRecordFixture(t)
	})
	write("messages.json", record{"Code": 1000, "Messages": []record{syntheticMessage(1)}})
	query := func(q string) record {
		return call("mail", record{"folder": "INBOX", "unread": false, "limit": 10, "query": q, "full_text": true})
	}
	hits := query("private")["messages"].([]any)
	if len(hits) != 1 {
		t.Fatal("missing decrypted hit")
	}
	id := hits[0].(record)["message_id"]
	args := record{"folder": "INBOX", "message_id": id}
	result := call("read_email", args)
	if result["body"] != "Private & synthetic\nZoë" || result["truncated"] != false || !reflect.DeepEqual(result["attachments"], []any{record{"name": "one.txt", "number": float64(1)}}) {
		t.Fatal("incorrect HTML projection or attachment index")
	}
	if len(query("hidden")["messages"].([]any)) != 0 {
		t.Fatal("matched hidden styles or script")
	}
	if call("read_email", record{"folder": "Archive", "message_id": id}) != nil || call("read_email", record{"folder": "INBOX", "message_id": "m1"}) != nil {
		t.Fatal("unbound read")
	}
	row := syntheticMessage(1)
	row["AddressID"] = "fixture-address"
	row["Body"] = "unencrypted"
	write("message.json", record{"Code": 1000, "Message": row})
	if call("read_email", args) != nil {
		t.Fatal("unvalidated plaintext returned")
	}
}

func TestFolderCountsAndBindings(t *testing.T) {
	_, write, call := startDriveFixture(t, record{"grants": []string{"content", "folders", "organize"}, "folders": []string{"INBOX", "Trash", "Archive", "Spam", "Sent"}})
	tag := record{"ID": "tag-id", "Name": "To review", "Type": 1}
	folder := record{"ID": "folder-id", "Name": "Filed", "Type": 3}
	write("labels.json", record{"Code": 1000, "Labels": []record{tag}})
	write("folders.json", record{"Code": 1000, "Labels": []record{folder}})
	write("counts.json", record{"Code": 1000, "Counts": []record{{"LabelID": "0", "Total": 1, "Unread": 2}}})
	if call("list_folders", record{}) != nil {
		t.Fatal("invalid count accepted")
	}
	write("counts.json", record{"Code": 1000, "Counts": []record{{"LabelID": "0", "Total": 10, "Unread": 3}, {"LabelID": "8", "Total": 77, "Unread": 7}}})
	names := call("list_folders", record{})["folders"].([]any)
	if len(names) != 7 || names[5].(record)["folder"] != "Labels/To review" || names[6].(record)["folder"] != "Folders/Filed" || strings.Contains(string(driveJSON(names)), "77") || !reflect.DeepEqual(names[0].(record)["counts"], record{"UNSEEN": "3", "MESSAGES": "10"}) {
		t.Fatal("folder inventory or counts")
	}
	write("counts.json", record{"Code": 1000, "Counts": []record{{"LabelID": "0", "Total": 11, "Unread": 4}}})
	if fresh := call("list_folders", record{})["folders"].([]any); fresh[0].(record)["counts"].(record)["MESSAGES"] != "11" {
		t.Fatal("repeated listing returned stale counts")
	}
	write("counts.json", record{"Code": 999})
	if call("list_folders", record{}) != nil {
		t.Fatal("count failure returned a stale listing")
	}
	write("counts.json", record{"Code": 1000, "Counts": []record{}})
	write("folders.json", record{"Code": 1000, "Labels": []record{}})
	if fresh := call("list_folders", record{})["folders"].([]any); len(fresh) != 6 {
		t.Fatal("failed count did not invalidate folder inventory")
	}
	write("folders.json", record{"Code": 1000, "Labels": []record{folder}})
	row := syntheticMessage(1)
	write("messages.json", record{"Code": 1000, "Messages": []record{row}})
	write("message.json", record{"Code": 1000, "Message": row})
	handle := func(folder string) any {
		return call("mail", record{"folder": folder, "limit": 1, "unread": false})["messages"].([]any)[0].(record)["message_id"]
	}
	for _, item := range []struct{ op, reply string }{{"archive_email", "archive"}, {"move_to_spam", "spam"}, {"delete_email", "trash"}} {
		write(item.reply+".json", record{"Code": 1000})
		args := record{"folder": "INBOX", "message_id": handle("INBOX")}
		if call(item.op, args)["accepted"] != true || call(item.op, args) != nil {
			t.Fatal("move or duplicate detection failed", item.op)
		}
	}
	write("tag.json", record{"Code": 1000})
	write("filed.json", record{"Code": 1000})
	args := record{"folder": "INBOX", "message_id": handle("INBOX")}
	for _, item := range []struct{ dest, wrong, right string }{{"Labels/To review", "move", "copy"}, {"Folders/Filed", "copy", "move"}} {
		args["destination"] = item.dest
		args["action"] = item.wrong
		if call("organize_email", args) != nil {
			t.Fatal("label and folder confused")
		}
		args["action"] = item.right
		if call("organize_email", args)["accepted"] != true {
			t.Fatal("filing failed")
		}
	}
	row["LabelIDs"] = []string{"folder-id"}
	row["Body"] = ""
	write("messages.json", record{"Code": 1000, "Messages": []record{row}})
	write("message.json", record{"Code": 1000, "Message": row})
	read := record{"folder": "Folders/Filed", "message_id": handle("Folders/Filed")}
	if call("read_email", read)["body"] != "" {
		t.Fatal("empty body lost")
	}
	replaced := maps.Clone(folder)
	replaced["ID"] = "changed"
	write("folders.json", record{"Code": 1000, "Labels": []record{replaced}})
	row["LabelIDs"] = []string{"changed"}
	write("message.json", record{"Code": 1000, "Message": row})
	if call("read_email", read) != nil {
		t.Fatal("reused handle after folder replacement")
	}
	write("folders.json", record{"Code": 1000, "Labels": []record{folder, replaced}})
	if call("list_folders", record{}) != nil {
		t.Fatal("ambiguous folder mapping")
	}
}

func TestCalendarKeySwitch(t *testing.T) {
	dir, write, call := startDriveFixture(t, record{"calendar_id": "fixture-calendar", "calendars": record{"calendar-1": "other"}, "worker_calendar": true, "worker_event_edit": true}, func(dir string) { t.Setenv("VM_RECORD_FIXTURE", dir); TestRecordFixture(t) })
	write("calendars.json", record{"Code": 1000, "Calendars": []record{{"ID": "fixture-calendar"}, {"ID": "other"}}})
	event := mailRecord(t, dir, "event.json")["Event"].(record)
	event["UID"] = "e1"
	event["StartTime"], event["EndTime"] = 1798106400, 1798110000
	boot := mailRecord(t, dir, "bootstrap.json")
	for _, id := range []string{"fixture-calendar", "other", "fixture-calendar"} {
		alias := "default"
		if id == "other" {
			alias = "calendar-1"
		}
		event["CalendarID"] = id
		boot["CalendarID"] = id
		boot["Keys"].([]any)[0].(record)["CalendarID"] = id
		write("bootstrap.json", boot)
		write("events.json", record{"Code": 1000, "Events": []record{event}})
		write("event.json", record{"Code": 1000, "Event": event})
		page := call("search_events", record{"calendar": alias, "query": "fixture", "start": "20261224T100000Z", "end": "20261224T110000Z", "offset": 0})
		if page == nil || len(page["items"].([]any)) != 1 {
			t.Fatal(alias, page)
		}
	}
}
