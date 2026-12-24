//go:build vmfixture

package main

import (
	"crypto/sha256"
	"fmt"
	"os"
	"strings"
	"testing"
)

func TestContactRevisionRecovery(t *testing.T) {
	dir, write, call := startDriveFixture(t, record{"contacts": true})
	args := record{"address": "fixture@example.invalid", "account_identity": fmt.Sprintf("%x", sha256.Sum256([]byte(`["account","fixture-owner"]`)))}
	card := func(id, name string) record {
		body := "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:" + id + "\r\nFN:" + name + "\r\nEND:VCARD\r\n"
		return record{"ID": id, "Cards": []record{{"Data": body, "Type": 0}}}
	}
	var index, rows []record
	for i := 0; i < 100; i++ {
		id := fmt.Sprintf("entry%d", i)
		index = append(index, record{"ID": id, "ModifyTime": 100})
		rows = append(rows, card(id, "Initial"))
	}
	list := func() { write("index0.json", record{"Code": 1000, "Total": 100, "Contacts": index}) }
	list()
	write("bulk0.json", record{"Code": 1000, "Contacts": rows[:50]})
	write("bulk1.json", record{"Code": 1000, "Contacts": rows[50:]})
	var lease string
	check := func(want string) {
		t.Helper()
		r := call("contact_snapshot", args)
		next, ok := r["report_lease"].(string)
		if !ok || len(next) != 64 || next == lease || r["unchanged"] != nil {
			t.Fatal("snapshot did not issue a fresh lease")
		}
		lease = next
		items, ok := r["cards"].([]any)
		if !ok || len(items) != 100 || !strings.Contains(items[0].(string), "FN:"+want+"\r\n") {
			t.Fatal("wrong snapshot", want)
		}
	}
	check("Initial")
	first := lease
	args["report_lease"] = first
	if r := call("contact_snapshot", args); r["unchanged"] != true || r["report_lease"] != first || r["cards"] != nil || r["account_identity"] != args["account_identity"] {
		t.Fatal("current lease was not confirmed")
	}
	delete(args, "report_lease")
	// A single changed revision or absent revision must fetch the exact ID.
	index[0]["ModifyTime"] = 101
	list()
	write("contact.json", record{"Code": 1000, "Contact": card("entry0", "Changed")})
	check("Changed")
	// The first lease must no longer skip the provider index.
	args["report_lease"] = first
	delete(index[0], "ModifyTime")
	list()
	for _, name := range []string{"First", "Second"} {
		write("contact.json", record{"Code": 1000, "Contact": card("entry0", name)})
		check(name)
	}
	index[0]["ModifyTime"] = 102
	list()
	write("contact.json", record{"Code": 1000, "Contact": card("entry0", "Restored")})
	check("Restored")
	status := dir + "/index0.json.status"
	if err := os.WriteFile(status, []byte("429 53"), 0600); err != nil {
		t.Fatal(err)
	}
	delete(args, "report_lease")
	if r := call("contact_snapshot", args); r["http"] != float64(429) || r["retry_after"] != float64(53) || r["cards"] != nil {
		t.Fatal("throttle lost or stale body")
	}
	if err := os.Remove(status); err != nil {
		t.Fatal(err)
	}
	// Identical revisions cannot resurrect pre-failure bodies.
	rows[0] = card("entry0", "Recovered")
	write("bulk0.json", record{"Code": 1000, "Contacts": rows[:50]})
	args["report_lease"] = lease
	check("Recovered")
	delete(args, "report_lease")
	index[1]["ID"] = index[0]["ID"]
	list()
	if call("contact_snapshot", args)["cards"] != nil {
		t.Fatal("duplicate index accepted")
	}
	index[1]["ID"] = "entry1"
	list()
	write("bulk0.json", record{"Code": 1000, "Contacts": []record{card("unknown", "Unknown")}})
	if call("contact_snapshot", args)["cards"] != nil {
		t.Fatal("reused stale records after incomplete scan")
	}
}

func TestDAVCreateThrottle(t *testing.T) {
	dir, write, call := startContactFixture(t, record{"contacts": true, "contact_write": true})
	write("contacts.json", record{"Code": 1000, "Total": 0, "Contacts": []record{}})
	write("contact_create.json", record{"Code": 999, "Error": "private"})
	if err := os.WriteFile(dir+"/contact_create.json.status", []byte("429 47"), 0600); err != nil {
		t.Fatal(err)
	}
	args := record{"address": "fixture@example.invalid", "account_identity": fmt.Sprintf("%x", sha256.Sum256([]byte(`["account","fixture-owner"]`))), "uid": "person", "expected": "", "content": "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:person\r\nFN:Example\r\nTEL:+01000\r\nEND:VCARD\r\n"}
	// Mock capture uses exclusive creation. A replay would return transport failure.
	if r := call("write_contact", args); r["http"] != float64(429) || r["retry_after"] != float64(47) || r["accepted"] != nil || strings.Contains(string(driveJSON(r)), "private") {
		t.Fatal("creation retried or wrong failure", r)
	}
}
