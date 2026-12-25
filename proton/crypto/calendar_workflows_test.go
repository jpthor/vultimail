//go:build vmfixture

package main

import (
	"encoding/json"
	"os"
	"strings"
	"testing"
)

func TestCalendarWorkflows(t *testing.T) {
	const sender = "fixture@example.invalid"
	dir, write, call := startDriveFixture(t, record{"calendar_id": "primary", "calendars": record{"calendar-1": "other"}, "worker_calendar": true, "worker_event_edit": true, "worker_rsvp": true, "senders": []string{sender}})
	write("calendars.json", record{"Code": 1000, "Calendars": []record{{"ID": "primary"}, {"ID": "other"}, {"ID": "secret"}}})
	list := call("list_calendars", record{"supports_pins": true})
	if list == nil {
		t.Fatal("calendar list")
	}
	pins := list["identities"].(map[string]any)
	if len(pins) != 2 || pins["default"] == pins["calendar-1"] {
		t.Fatal("calendar isolation")
	}
	const start = "20261224T100000Z"
	const end = "20261224T110000Z"
	const lo = 1798106400
	const card = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nBEGIN:VEVENT\r\nUID:demo\r\nDTSTART:" + start + "\r\nDTEND:" + end + "\r\nLOCATION:Room\r\nSUMMARY:Review\r\nORGANIZER:mailto:organizer@example.invalid\r\nATTENDEE;X-PM-TOKEN=xyz:mailto:" + sender + "\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
	member := record{"ID": "member", "Token": "xyz", "Status": 3}
	event := record{"ID": "instance", "UID": "demo", "CalendarID": "other", "StartTime": lo, "EndTime": lo + 3600, "SharedEvents": []record{{"Type": 0, "Data": card}}, "IsOrganizer": 0, "Attendees": []record{member}}
	write("event.json", record{"Code": 1000, "Event": event})
	write("events.json", record{"Code": 1000, "Events": []record{event}})
	query := record{"query": "review", "start": start, "end": end, "calendar": "calendar-1", "offset": 0}
	page := call("search_events", query)
	if page == nil || len(page["items"].([]any)) != 1 {
		t.Fatal(page)
	}
	handle := page["items"].([]any)[0].(map[string]any)["event_id"]
	get := call("get_event", record{"event_id": handle})
	if get["location"] != "Room" || get["attendees"] != float64(1) || get["snapshot"] == nil {
		t.Fatal(get)
	}
	reply := record{"event_id": handle, "attendee": sender, "snapshot": get["snapshot"], "response": "accepted"}
	if r := call("rsvp_event", reply); r["verified"] != true || r["verification_scope"] != "attendee_calendar" || r["organizer_delivery_verified"] != false {
		t.Fatal("idempotent RSVP", r)
	}
	member["Status"] = 2
	write("event.json", record{"Code": 1000, "Event": event})
	if call("rsvp_event", reply) != nil {
		t.Fatal("stale RSVP")
	}
	newTag := call("get_event", record{"event_id": handle})["snapshot"]
	if newTag == get["snapshot"] || call("rsvp_event", reply) != nil {
		t.Fatal("new read revived stale approval")
	}
	reply["snapshot"] = newTag
	write("rsvp.json", record{"Code": 1000})
	member["Status"] = 3
	write("post_rsvp.json", record{"Code": 1000, "Event": event})
	if r := call("rsvp_event", reply); r["verified"] != true || r["verification_scope"] != "attendee_calendar" || r["organizer_delivery_verified"] != false || r["response"] != "ACCEPTED" {
		t.Fatal("RSVP not verified", r)
	}
	var change record
	if json.Unmarshal(fixture[[]byte](t)(os.ReadFile(dir+"/rsvp.request")), &change) != nil || change["Status"] != float64(3) || change["UpdateTime"] == nil {
		t.Fatal("wrong RSVP request")
	}
	if call("rsvp_event", reply) != nil {
		t.Fatal("replayed RSVP")
	}
	bound := record{"action": "read_event", "fields": record{"path": handle}, "identity": pins["default"]}
	if call("bound_calendar", bound) != nil {
		t.Fatal("cross-calendar read")
	}
	bound["identity"] = pins["calendar-1"]
	if call("bound_calendar", bound) == nil {
		t.Fatal("selected calendar read")
	}
	busy := record{"start": start, "end": end, "attendee": sender}
	schedule := record{"IsDataAccessible": false, "BusyTimeSlots": []record{{"Start": lo - 100, "End": lo + 600}}, "More": false}
	write("busy.json", record{"Code": 1000, "BusySchedule": schedule})
	if call("check_availability", busy) != nil {
		t.Fatal("unknown schedule reported")
	}
	schedule["IsDataAccessible"] = true
	write("busy.json", record{"Code": 1000, "BusySchedule": schedule})
	slots := call("check_availability", busy)
	if slots["available"] != false || strings.Count(slots["freebusy"].(string), "FREEBUSY:"+start+"/20261224T101000Z") != 1 {
		t.Fatal(slots)
	}
}
