//go:build vmfixture

package main

import (
	"bytes"
	"encoding/json"
	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func TestCalendarInvitations(t *testing.T) {
	const sender = "fixture@example.invalid"
	const guest = "guest@example.invalid"
	policy := record{"calendar_id": "fixture-calendar", "calendars": record{"calendar-2": "shared-calendar"}, "worker_calendar": true, "worker_event_create": true, "worker_event_edit": true, "worker_event_delete": true, "grants": []string{"send"}, "senders": []string{sender}}
	dir, save, call := startContactFixture(t, policy, func(write func(string, record), ring *pgp.KeyRing) {
		pass := []byte("synthetic-pass")
		k := fixture[*pgp.Key](t)(pgp.GenerateKey("calendar", sender, "x25519", 0))
		defer k.ClearPrivateParams()
		locked := fixture[*pgp.Key](t)(k.Lock(pass))
		write("bootstrap.json", record{"Code": 1000, "CalendarID": "fixture-calendar", "Members": []record{{"AddressID": "addr", "ID": "member"}}, "Keys": []record{{"ID": "k", "PrivateKey": fixture[string](t)(locked.Armor()), "Primary": 1, "Active": 1}}, "Passphrase": record{"MemberPassphrases": []record{{"MemberID": "member", "Passphrase": driveWrap(ring, pass, nil), "Signature": driveSign(ring, pass)}}}})
		write("calendars.json", record{"Code": 1000, "Calendars": []record{{"ID": "fixture-calendar"}, {"ID": "shared-calendar", "Members": []record{{"AddressID": "addr", "Permissions": 112}}}}})
	})
	save("canonical.json", record{"Code": 1001, "Responses": []record{{"Email": guest, "Response": record{"Code": 1000, "CanonicalEmail": guest}}}})
	save("keys.json", record{"Code": 1000, "RecipientType": 2, "Keys": []record{}})
	save("event_sync.json", record{"Code": 1001, "Responses": []record{{"Response": record{"Code": 1000, "Event": record{"ID": "e1"}}}}})
	save("draft.json", record{"Code": 1000, "Message": record{"ID": "d1"}})
	save("upload.json", record{"Code": 1000, "Attachment": record{"ID": "a1"}})
	save("send.json", record{"Code": 1000, "Sent": record{"ID": "s1"}})
	submit := func(op string, fields record) record {
		return call("calendar_invitation", record{"action": op, "fields": fields})
	}
	local := record{"calendar": "default", "sender": sender, "attendees": []string{guest}, "title": "Early meeting", "timezone": "America/New_York", "start": "20240310T023000", "end": "20240310T040000"}
	if submit("create_event", local) != nil {
		t.Fatal("nonexistent local time accepted")
	}
	local["start"] = "20240310T033000"
	local["rrule"] = "FREQ=WEEKLY;BYDAY=SU;COUNT=2"
	previewLocal := submit("create_event", local)
	view, ok := previewLocal["preview"].(record)
	if !ok || view["timezone"] != "America/New_York" || view["start"] != "20240310T073000Z" || view["end"] != "20240310T080000Z" {
		t.Fatalf("invalid local preview %+v", view)
	}
	capture := filepath.Join(dir, "event_sync.request")
	clean := func() {
		t.Helper()
		if _, e := os.Stat(capture); !os.IsNotExist(e) {
			t.Fatal("unapproved event write")
		}
	}
	args := record{"sender": sender, "attendees": []string{guest}, "calendar": "default", "title": "Internal notes", "start": "20261224T100000Z", "end": "20261224T110000Z"}
	preview := submit("create_event", args)
	if preview["requires_confirmation"] != true || preview["confirmation"] == nil {
		t.Fatal("missing invitation preview")
	}
	clean()
	args["confirmation"] = preview["confirmation"]
	args["title"] = "changed"
	if submit("create_event", args) != nil {
		t.Fatal("changed request accepted")
	}
	args["title"] = "Internal notes"
	if submit("create_event", args) != nil {
		t.Fatal("spent confirmation accepted")
	}
	clean()
	delete(args, "confirmation")
	args["confirmation"] = submit("create_event", args)["confirmation"]
	created := submit("create_event", args)
	if created["created"] != true || created["delivery"] != "submitted" || created["path"] == nil {
		t.Fatalf("creation or delivery failed %+v", created)
	}
	read := func() record {
		t.Helper()
		b := fixture[[]byte](t)(os.ReadFile(capture))
		if bytes.Contains(b, []byte(guest)) || bytes.Contains(b, []byte("Internal notes")) {
			t.Fatal("unencrypted attendee or event title")
		}
		var batch struct{ Events []record }
		if json.Unmarshal(b, &batch) != nil || len(batch.Events) != 1 {
			t.Fatal("bad event batch")
		}
		if err := os.Remove(capture); err != nil {
			t.Fatal(err)
		}
		return batch.Events[0]
	}
	event := read()["Event"].(record)
	if len(event["Attendees"].([]any)) != 1 || len(event["AttendeesEventContent"].([]any)) != 1 {
		t.Fatal("missing attendee wire data")
	}
	event["ID"] = "e1"
	event["CalendarID"] = "fixture-calendar"
	response := event["Attendees"].([]any)[0].(record)
	response["Status"], response["Comment"] = 1, "yes"
	event["SharedEvents"] = event["SharedEventContent"]
	event["AttendeesEvents"] = event["AttendeesEventContent"]
	save("event.json", record{"Code": 1000, "Event": event})
	if submit("create_event", args) != nil {
		t.Fatal("confirmation replay accepted")
	}
	clean()
	fetched := call("read_event", record{"path": created["path"]})
	if fetched["etag"] == nil {
		t.Fatalf("cannot read created event %+v", fetched)
	}
	update := record{"sender": sender, "attendees": []string{guest}, "event_id": created["path"], "snapshot": fetched["etag"], "location": "Private room"}
	update["confirmation"] = submit("update_event", update)["confirmation"]
	clean()
	// A lost mail reply follows an accepted write. It cannot trigger automatic resubmission.
	save("send.json", record{"Code": 999})
	edited := submit("update_event", update)
	if edited["updated"] != true || edited["delivery"] != "unconfirmed" || edited["warning"] == nil {
		t.Fatalf("unexpected partial delivery status %+v", edited)
	}
	changed := read()["Event"].(record)
	kept := changed["Attendees"].([]any)[0].(record)
	if kept["Status"] != float64(1) || kept["Comment"] != "yes" || !strings.Contains(changed["SharedEventContent"].([]any)[0].(record)["Data"].(string), "SEQUENCE:1") {
		t.Fatal("attendee response or event sequence lost")
	}
	for _, key := range []string{"SharedEventContent", "AttendeesEventContent", "Attendees"} {
		event[key] = changed[key]
	}
	event["SharedEvents"] = changed["SharedEventContent"]
	event["AttendeesEvents"] = changed["AttendeesEventContent"]
	save("event.json", record{"Code": 1000, "Event": event})
	save("send.json", record{"Code": 1000, "Sent": record{"ID": "s1"}})
	if submit("update_event", update) != nil {
		t.Fatal("replayed an uncertain submission")
	}
	clean()
	fetched = call("read_event", record{"path": created["path"]})
	if fetched["etag"] == nil || !bytes.Contains([]byte(fetched["content"].(string)), []byte("LOCATION:Private room")) {
		t.Fatal("edit missing")
	}
	remove := record{"sender": sender, "attendees": []string{guest}, "event_id": created["path"], "snapshot": fetched["etag"]}
	approval := submit("delete_event", remove)
	if approval["requires_confirmation"] != true {
		t.Fatal("missing cancellation preview")
	}
	clean()
	remove["confirmation"] = approval["confirmation"]
	deleted := submit("delete_event", remove)
	if deleted["deleted"] != true || deleted["delivery"] != "submitted" || read()["ID"] != "e1" {
		t.Fatalf("delete or cancellation failed %+v", deleted)
	}
	// The legacy VEVENT builder omitted DTSTAMP. Rebuild from the approved
	// fields, and never forward extra properties or a hidden audience.
	const raw = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:original\r\nDTSTART:20261224T100000Z\r\nDTEND:20261224T110000Z\r\nSUMMARY:Private\r\nRRULE:FREQ=WEEKLY;COUNT=4\r\nEND:VEVENT\r\nEND:VCALENDAR"
	card := record{"sender": sender, "attendees": []string{guest}, "calendar": "default"}
	for _, extra := range []string{"UID:other", "ATTENDEE:mailto:other@example.invalid", "ORGANIZER:mailto:other@example.invalid", "BEGIN:VALARM", "METHOD:REQUEST", "DTSTART:20261224T120000Z"} {
		card["icalendar"] = strings.Replace(raw, "END:VEVENT", extra+"\r\nEND:VEVENT", 1)
		if submit("save_event", card) != nil {
			t.Fatal("ambiguous event accepted", extra)
		}
	}
	clean()
	card["icalendar"] = raw
	card["confirmation"] = submit("save_event", card)["confirmation"]
	if result := submit("save_event", card); result["delivery"] != "submitted" {
		t.Fatalf("legacy save failed: %+v", result)
	}
	stored := read()["Event"].(record)["SharedEventContent"].([]any)[0].(record)["Data"].(string)
	if !strings.Contains(stored, "UID:original") || !strings.Contains(stored, "RRULE:FREQ=WEEKLY;COUNT=4") || !strings.Contains(stored, "DTSTAMP:") {
		t.Fatal("missing signed event fields")
	}
	local["confirmation"] = previewLocal["confirmation"]
	if result := submit("create_event", local); result["delivery"] != "submitted" {
		t.Fatalf("local create failed: %+v", result)
	}
	stored = read()["Event"].(record)["SharedEventContent"].([]any)[0].(record)["Data"].(string)
	if !strings.Contains(stored, "DTSTART;TZID=America/New_York:20240310T033000") {
		t.Fatal("recurrence lost wall clock")
	}
	// Calendar edit permission is separate from authority to invite for an event.
	boot := mailRecord(t, dir, "bootstrap.json")
	boot["CalendarID"] = "shared-calendar"
	boot["Members"].([]any)[0].(record)["Permissions"] = 112
	save("bootstrap.json", boot)
	plain := call("create_event", record{"calendar": "calendar-2", "title": "Team sync", "start": "20261224T100000Z", "end": "20261224T110000Z"})
	if plain["path"] == nil {
		t.Fatal("shared event create", plain)
	}
	shared := read()["Event"].(record)
	shared["ID"], shared["CalendarID"] = "e1", "shared-calendar"
	shared["SharedEvents"] = shared["SharedEventContent"]
	delete(shared, "SharedEventContent")
	shared["AttendeesInfo"] = record{"Attendees": []record{}, "MoreAttendees": 0}
	shared["AttendeesEvents"] = []record{}
	store := func(organizer int) {
		shared["IsOrganizer"] = organizer
		save("event.json", record{"Code": 1000, "Event": shared})
	}
	store(0)
	fresh := call("read_event", record{"path": plain["path"]})
	add := record{"event_id": plain["path"], "sender": sender, "snapshot": fresh["etag"], "attendees": []string{guest}}
	if denied := submit("update_event", add); denied["request_error"] != "calendar-organizer" || denied["confirmation"] != nil {
		t.Fatal("non-organizer received ambiguous preview", denied["requires_confirmation"])
	}
	clean()
	store(1)
	review := submit("update_event", add)
	if review["confirmation"] == nil || review["preview"].(record)["calendar"] != "calendar-2" {
		t.Fatal("missing shared preview", review)
	}
	add["confirmation"] = review["confirmation"]
	store(0)
	if denied := submit("update_event", add); denied["request_error"] != "calendar-organizer" {
		t.Fatal("missed organizer change", denied)
	}
	clean()
	store(1)
	if submit("update_event", add) != nil {
		t.Fatal("replayed confirmation")
	}
	delete(add, "confirmation")
	// A provider rejection after approval must survive the invitation wrapper.
	save("event_sync.json", record{"Code": 2025, "Error": "private provider text"})
	add["confirmation"] = submit("update_event", add)["confirmation"]
	failed := submit("update_event", add)
	if failed["write_error"] != "calendar-sync" || failed["delivery"] != nil || bytes.Contains(driveJSON(failed), []byte("private provider text")) {
		t.Fatal("lost sync failure or leaked provider text")
	}
	if err := os.Remove(capture); err != nil {
		t.Fatal(err)
	}
	if submit("update_event", add) != nil {
		t.Fatal("failed confirmation replay")
	}
	clean()
	delete(add, "confirmation")
	save("event_sync.json", record{"Code": 1001, "Responses": []record{{"Response": record{"Code": 1000, "Event": record{"ID": "e1"}}}}})
	add["confirmation"] = submit("update_event", add)["confirmation"]
	if got := submit("update_event", add); got["updated"] != true || got["delivery"] != "submitted" {
		t.Fatal("adding first attendee failed", got)
	}
	added := read()["Event"].(record)
	if len(added["Attendees"].([]any)) != 1 {
		t.Fatal("first attendee missing")
	}
	shared["SharedEvents"] = added["SharedEventContent"]
	shared["AttendeesEvents"] = added["AttendeesEventContent"]
	shared["Attendees"] = added["Attendees"]
	first := added["Attendees"].([]any)[0].(record)
	detail := record{"ID": "row-1", "Token": first["Token"], "Status": first["Status"], "UpdateTime": nil,
		"Comment": record{"Type": 0, "Message": "fixture"}}
	shared["AttendeesInfo"] = record{"Attendees": []record{detail}, "MoreAttendees": 0}
	store(1)
	fresh = call("read_event", record{"path": plain["path"]})
	for _, key := range []string{"Token", "Status"} {
		old := detail[key]
		if key == "Token" {
			detail[key] = "unapproved"
		} else {
			detail[key] = 3
		}
		store(1)
		bad := record{"event_id": plain["path"], "sender": sender, "snapshot": fresh["etag"], "attendees": []string{guest}}
		bad["confirmation"] = submit("delete_event", bad)["confirmation"]
		if result := submit("delete_event", bad); result["write_error"] != "calendar-guest-state" {
			t.Fatal("conflicting guest metadata", key, result)
		}
		clean()
		detail[key] = old
	}
	store(1)
	for _, op := range []string{"update_event", "delete_event"} {
		undo := record{"event_id": plain["path"], "sender": sender, "snapshot": fresh["etag"], "attendees": []string{guest}}
		if op == "update_event" {
			undo["attendees"] = []string{}
			undo["remove_attendees"] = []string{guest}
		}
		review := submit(op, undo)
		if review["confirmation"] == nil {
			t.Fatal("missing undo preview", op, review)
		}
		clean()
		undo["confirmation"] = review["confirmation"]
		if result := submit(op, undo); result["delivery"] != "submitted" {
			t.Fatal("undo failed", op, result)
		}
		batch := mailRecord(t, dir, "event_sync.request")["Events"].([]any)[0].(record)
		if batch["ID"] != "e1" {
			t.Fatal("wrong target")
		}
		if op == "update_event" {
			wire := batch["Event"].(record)
			if len(wire["Attendees"].([]any)) != 0 || wire["RemovedAttendeeAddresses"].([]any)[0] != guest {
				t.Fatal("missing attendee removal")
			}
		}
		if err := os.Remove(capture); err != nil {
			t.Fatal(err)
		}
	}
}

func TestPlainCalendarWrites(t *testing.T) {
	const sender = "fixture@example.invalid"
	policy := record{"calendar_id": "fixture-calendar", "worker_calendar": true, "worker_event_create": true, "worker_event_edit": true, "worker_event_delete": true}
	dir, save, call := startContactFixture(t, policy, func(write func(string, record), ring *pgp.KeyRing) {
		pass := []byte("synthetic-pass")
		k := fixture[*pgp.Key](t)(pgp.GenerateKey("calendar", sender, "x25519", 0))
		defer k.ClearPrivateParams()
		locked := fixture[*pgp.Key](t)(k.Lock(pass))
		write("bootstrap.json", record{"Code": 1000, "Members": []record{{"AddressID": "addr", "ID": "member"}}, "Keys": []record{{"ID": "k", "CalendarID": "fixture-calendar", "PrivateKey": fixture[string](t)(locked.Armor()), "Primary": 1, "Active": 1}}, "Passphrase": record{"MemberPassphrases": []record{{"MemberID": "member", "Passphrase": driveWrap(ring, pass, nil), "Signature": driveSign(ring, pass)}}}})

	})
	save("event_sync.json", record{"Code": 1001, "Responses": []record{{"Response": record{"Code": 1000, "Event": record{"ID": "e1"}}}}})
	for _, tc := range []struct {
		op   string
		args record
	}{
		{"create_event", record{"calendar": "default", "title": "Test", "start": "20261224T100000Z", "end": "20261224T103000Z"}},
		{"create_event", record{"calendar": "default", "title": "Test", "start": "20261224T100000", "end": "20261224T103000", "timezone": "Asia/Dubai"}},
		{"save_event", record{"calendar": "default", "path": "", "etag": "", "icalendar": "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:fixture\r\nDTSTAMP:20261224T090000Z\r\nDTSTART:20261224T100000Z\r\nDTEND:20261224T103000Z\r\nSUMMARY:Test\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"}},
	} {
		got := call(tc.op, tc.args)
		if got["path"] == nil {
			t.Fatalf("%s failed: %v", tc.op, got)
		}
		if tc.op == "create_event" && tc.args["timezone"] == nil {
			file := filepath.Join(dir, "event_sync.request")
			event := mailRecord(t, dir, "event_sync.request")["Events"].([]any)[0].(record)["Event"].(record)
			event["ID"], event["CalendarID"] = "e1", "fixture-calendar"
			event["StartTime"], event["EndTime"] = 1798106400, 1798108200
			event["SharedEvents"] = event["SharedEventContent"]
			blocks := event["SharedEvents"].([]any)
			blocks[0], blocks[1] = blocks[1], blocks[0]
			delete(event, "SharedEventContent")
			event["AttendeesEvents"] = []record{}
			event["AttendeesInfo"] = record{"Attendees": []record{}, "MoreAttendees": 0}
			event["Notifications"] = []record{{"Type": 1, "Trigger": "-PT15M"}}
			save("event.json", record{"Code": 1000, "Event": event})
			handle := got["path"]
			previous := call("get_event", record{"event_id": handle})
			if previous["snapshot"] == nil {
				t.Fatal("read back failed")
			}
			change := record{"event_id": handle, "snapshot": previous["snapshot"], "title": "Changed"}
			if err := os.Remove(file); err != nil {
				t.Fatal(err)
			}
			for _, info := range []record{
				{"Attendees": []record{{"Email": "guest@example.invalid"}}, "MoreAttendees": 0},
				{"Attendees": []record{}, "MoreAttendees": 1},
				{"Attendees": []record{}, "MoreAttendees": true},
				{"Attendees": []record{}},
			} {
				event["AttendeesInfo"] = info
				save("event.json", record{"Code": 1000, "Event": event})
				if result := call("update_event", change); result["write_error"] != "calendar-metadata" {
					t.Fatal("unsafe attendee metadata", result)
				}
				noMailMutation(t, dir, "event_sync")
			}
			event["AttendeesInfo"] = record{"Attendees": []record{}, "MoreAttendees": false}
			for _, invalid := range []record{
				{"Type": 2, "Trigger": "-PT1M"},
				{"Type": 1, "Trigger": "-PT1M", "Email": "guest@example.invalid"},
				{"Type": 0, "Trigger": "bad\nvalue"},
			} {
				event["Notifications"] = []record{invalid}
				save("event.json", record{"Code": 1000, "Event": event})
				if result := call("update_event", change); result["write_error"] != "calendar-reminders" {
					t.Fatal("unsafe reminder metadata", result)
				}
				noMailMutation(t, dir, "event_sync")
			}
			event["AttendeesInfo"] = []record{}
			event["MoreAttendees"] = 1
			save("event.json", record{"Code": 1000, "Event": event})
			if got := call("update_event", change); got["write_error"] != "calendar-metadata" {
				t.Fatal("hidden attendee accepted", got)
			}
			noMailMutation(t, dir, "event_sync")
			delete(event, "MoreAttendees")
			event["Notifications"] = []record{{"Type": 1, "Trigger": "-PT15M"}, {"Type": 0, "Trigger": "-P1D"}}
			save("event.json", record{"Code": 1000, "Event": event})
			checkReminders := func() {
				t.Helper()
				saved := mailRecord(t, dir, "event_sync.request")["Events"].([]any)[0].(record)["Event"].(record)
				want := fixture[[]byte](t)(json.Marshal(event["Notifications"]))
				got := fixture[[]byte](t)(json.Marshal(saved["Notifications"]))
				if !bytes.Equal(got, want) {
					t.Fatal("existing reminders changed during edit")
				}
			}
			if result := call("update_event", change); result["path"] != handle {
				t.Fatal("update failed", result)
			}
			checkReminders()
			if err := os.Remove(file); err != nil {
				t.Fatal(err)
			}
			raw := call("read_event", record{"path": handle})
			updated := strings.Replace(raw["content"].(string), "SUMMARY:Test", "SUMMARY:Edited", 1)
			if updated == raw["content"] {
				t.Fatal("missing summary")
			}
			if result := call("save_event", record{"calendar": "default", "path": handle, "etag": raw["etag"], "icalendar": updated}); result["path"] != handle {
				t.Fatal("save edit failed", result)
			}
			checkReminders()
			if err := os.Remove(file); err != nil {
				t.Fatal(err)
			}
			delete(change, "title")
			if result := call("delete_event", change); result["deleted"] != true {
				t.Fatal("delete failed", result)
			}
		}
		if err := os.Remove(filepath.Join(dir, "event_sync.request")); err != nil {
			t.Fatal(err)
		}
	}

	plain := record{"calendar": "default", "title": "Test", "start": "20261224T100000Z", "end": "20261224T103000Z"}
	save("event_sync.json", record{"Code": 1001, "Responses": []record{{"Response": record{"Code": 2222, "Error": "private"}}}})
	if got := call("create_event", plain); got["write_error"] != "calendar-sync" || got["code"] != float64(2222) || len(got) != 3 {
		t.Fatalf("unsafe sync failure: %v", got)
	}
	if err := os.Remove(filepath.Join(dir, "event_sync.request")); err != nil {
		t.Fatal(err)
	}
	bootstrap := mailRecord(t, dir, "bootstrap.json")
	bootstrap["CalendarID"] = "different"
	save("bootstrap.json", bootstrap)
	if got := call("create_event", plain); got["write_error"] != "calendar-member-or-key" {
		t.Fatal("conflicting binding accepted", got)
	}
	noMailMutation(t, dir, "event_sync")
}
