//go:build vmfixture

package main

import (
	"crypto/sha256"
	"fmt"
	"strings"
	"testing"
)

func TestBulkContacts(t *testing.T) {
	_, write, call := startDriveFixture(t, record{"contacts": true})
	pin := fmt.Sprintf("%x", sha256.Sum256([]byte("[\"account\",\"fixture-owner\"]")))
	args := record{"address": "fixture@example.invalid", "account_identity": pin}
	const count = 2969
	var index, export []record
	for i := 0; i < count; i++ {
		id := fmt.Sprintf("c%04d", i)
		index = append(index, record{"ID": id})
		body := "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:" + id + "\r\nFN:Example\r\nTEL:tel:+15550100\r\nEND:VCARD\r\n"
		row := record{"ID": id, "Cards": []record{{"Data": body, "Type": 0}}}
		if i == 0 {
			write("contact.json", record{"Code": 1000, "Contact": row})
		} else {
			export = append(export, row)
		}
	}
	for i := 0; i < count; i += 500 {
		write(fmt.Sprintf("index%d.json", i/500), record{"Code": 1000, "Total": count, "Contacts": index[i:min(i+500, count)]})
	}
	for i, j := 0, len(export)-1; i < j; i, j = i+1, j-1 {
		export[i], export[j] = export[j], export[i]
	}
	export = append(export, export[0])
	for i := 0; i < len(export); i += 50 {
		write(fmt.Sprintf("bulk%d.json", i/50), record{"Code": 1000, "Contacts": export[i:min(i+50, len(export))]})
	}
	result := call("contact_snapshot", args)
	if result == nil {
		t.Fatal("incomplete inventory")
	}
	items := result["cards"].([]any)
	if len(items) != count || !strings.Contains(items[0].(string), "UID:c0000") || !strings.Contains(items[count-1].(string), "UID:c2968") {
		t.Fatal("wrong inventory order")
	}
	write("bulk0.json", record{"Code": 1000, "Contacts": []record{export[0], {"ID": export[0]["ID"], "Cards": export[1]["Cards"]}}})
	if r := call("contact_snapshot", args); r["cards"] != nil {
		t.Fatal("accepted conflicting export")
	}
	write("index1.json", record{"Code": 1000, "Total": count + 1, "Contacts": index[500:1000]})
	if r := call("contact_snapshot", args); r["cards"] != nil {
		t.Fatal("accepted changing index")
	}
}
