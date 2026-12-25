//go:build vmfixture

package main

import (
	"bufio"
	"bytes"
	"encoding/json"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// Only the isolated owner with synthetic HTTP, account and storage fixtures.
func startContactFixture(t *testing.T, scope record, prepare ...func(func(string, record), *pgp.KeyRing)) (string, func(string, record), func(string, record) record) {
	t.Helper()
	bin := os.Getenv("VULTIMAIL_AUTH_MOCK_BIN")
	if bin == "" {
		t.Skip("mock-linked owner required")
	}
	if !filepath.IsAbs(bin) || filepath.Base(bin) != "vultimail-auth-mock" {
		t.Fatal("invalid fixture binary")
	}
	dir := fixture[string](t)(os.MkdirTemp("/tmp", "vm-contact-"))
	t.Cleanup(func() { os.RemoveAll(dir) })
	write := func(name string, value record) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(dir, name), driveJSON(value), 0600); err != nil {
			t.Fatal(err)
		}
	}
	key := strings.Repeat("a", 64)
	policy := record{"fingerprint": strings.Repeat("A", 40), "token": key, "user_id": "fixture-owner", "address": "fixture@example.invalid", "mail": true, "blocked_senders": []string{}}
	for key, value := range scope {
		policy[key] = value
	}
	write("policy.json", policy)
	const email = "fixture@example.invalid"
	const pass = "fake-pass"
	secret := fixture[*pgp.Key](t)(pgp.GenerateKey("synthetic", email, "x25519", 0))
	t.Cleanup(func() { secret.ClearPrivateParams() })
	locked := fixture[*pgp.Key](t)(secret.Lock([]byte(pass)))
	ring := fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(secret))
	person := record{"ID": "fixture-user-key", "Primary": 1, "Active": 1, "PrivateKey": fixture[string](t)(locked.Armor())}
	write("users.json", record{"Code": 1000, "User": record{"ID": "fixture-owner", "Keys": []record{person}}})
	write("addresses.json", record{"Code": 1000, "Addresses": []record{{"ID": "addr", "Email": email, "Status": 1, "Send": 1, "Keys": []record{person}}}})
	write("protonlite-session."+strings.Repeat("A", 40)+".gpg", record{"version": 1, "uid": "fixture-uid", "username": email, "access_token": "fixture-access", "refresh_token": "fixture-refresh", "salted_key_pass": pass})
	write("emails.json", record{"Code": 1000, "Total": 2, "ContactEmails": []record{
		{"Email": email, "ID": "a", "ContactID": "c1", "LabelIDs": []string{"grp"}},
		{"Email": email, "ID": "b", "ContactID": "c2", "LabelIDs": []string{}},
	}})
	write("groups.json", record{"Code": 1000, "Labels": []record{{"Type": 2, "Name": "Team", "ID": "grp"}}})
	write("contacts.json", record{"Code": 1000, "Total": 2, "Contacts": []record{{"ID": "c1"}, {"ID": "c2"}}})
	write("contact_update.json", record{"Code": 1000})
	for i, id := range []string{"c1", "c2"} {
		head := "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:" + id + "\r\n"
		visible := head + "FN:Name " + id + "\r\nEMAIL:" + email + "\r\nEND:VCARD\r\n"
		hidden := head + []string{"NOTE:Private", "TEL;TYPE=cell:+1 (555) 000-0011"}[i] + "\r\nEND:VCARD\r\n"
		write([]string{"contact.json", "contact2.json"}[i], record{"Code": 1000, "Contact": record{"ID": id, "Cards": json.RawMessage(sealCards(ring, visible, hidden))}})
	}
	for _, setup := range prepare {
		setup(write, ring)
	}
	cmd := exec.Command(bin)
	cmd.Env = []string{"VM_CONTACT_CAPTURE=1", "VM_LABEL_CAPTURE=1", "VULTIMAIL_AUTH_DIR=" + dir, "VULTIMAIL_MOCK_DIR=" + dir, "VM_EVENT_CAPTURE=1"}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { cmd.Process.Kill(); cmd.Wait() })
	path := filepath.Join(dir, "socket")
	for i := 0; i < 500; i++ {
		if _, err := os.Stat(path); err == nil {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	call := func(op string, args record) record {
		t.Helper()
		conn := fixture[net.Conn](t)(net.DialTimeout("unix", path, 3*time.Second))
		defer conn.Close()
		conn.SetDeadline(time.Now().Add(10 * time.Second))
		if err := json.NewEncoder(conn).Encode([]any{key, op, args}); err != nil {
			t.Fatal(err)
		}
		data := fixture[[]byte](t)(bufio.NewReader(conn).ReadBytes('\n'))
		for _, bad := range []string{"PGP ", "hidden-link", "pass-share", "KeyPacket", "READ", "ADMIN", "WAIT"} {
			if bytes.Contains(data, []byte(bad)) {
				t.Fatal("private information in contact response")
			}
		}
		var result record
		if err := json.Unmarshal(data, &result); err != nil {
			t.Fatal(err)
		}
		return result
	}
	return dir, write, call
}
func TestContactWorkflows(t *testing.T) {
	dir, write, call := startContactFixture(t, record{"contacts": true, "worker_contacts": true, "contact_grants": []string{"contact_details", "contact_edit", "contact_create", "groups"}})
	list := call("find_duplicate_contacts", record{})
	if list == nil {
		t.Fatal("duplicates failed")
	}
	ids := list["items"].([]any)[0].(record)["contacts"].([]any)
	get := func(id any) record { return call("get_contact", record{"contact_id": id}) }
	if got := get(ids[1]); got == nil || got["phones"].([]any)[0] != "+1 (555) 000-0011" {
		t.Fatal("telephone", got)
	}
	if get("c1") != nil {
		t.Fatal("accepted raw ID")
	}
	groups := call("list_contact_groups", record{})
	if groups == nil || groups["groups"].([]any)[0].(record)["name"] != "Team" {
		t.Fatal("missing group", groups)
	}
	req := record{"pairs": []record{{"source": ids[1], "target": ids[0]}}}
	preview := call("merge_contact_batch", req)
	if preview["requires_confirmation"] != true || !bytes.Contains(driveJSON(preview), []byte("+1 (555) 000-0011")) {
		t.Fatal("missing merge review", preview)
	}
	req["confirmation"] = preview["confirmation"]
	result := call("merge_contact_batch", req)
	if result["source_preserved"] != true || result["snapshot_id"] == nil {
		t.Fatal("merge failed", result)
	}
	if call("merge_contact_batch", req) != nil {
		t.Fatal("reused merge confirmation")
	}
	id := result["snapshot_id"].(string)
	if call("list_contact_snapshots", record{})["snapshots"].([]any)[0] != id {
		t.Fatal("snapshot missing")
	}
	files := fixture[[]string](t)(filepath.Glob(filepath.Join(dir, "contact-recovery", "*", id)))
	data := fixture[[]byte](t)(os.ReadFile(files[0]))
	if !bytes.Contains(data, []byte("BEGIN PGP MESSAGE")) || bytes.Contains(data, []byte("Private")) {
		t.Fatal("plaintext snapshot")
	}
	request := filepath.Join(dir, "contact_update.request")
	var merged record
	if json.Unmarshal(fixture[[]byte](t)(os.ReadFile(request)), &merged) != nil || os.Remove(request) != nil {
		t.Fatal("expected update")
	}
	merged["ID"] = "c1"
	// A provider may serialize the same detached signature with CRLF.
	for _, card := range merged["Cards"].([]any) {
		c := card.(record)
		c["Signature"] = strings.ReplaceAll(strings.ReplaceAll(c["Signature"].(string), "\r\n", "\n"), "\n", "\r\n") + "\r\n"
	}
	write("contact.json", record{"Code": 1000, "Contact": merged})
	undo := record{"snapshot_id": id}
	review := call("undo_contact_batch", undo)
	if review["requires_confirmation"] != true || review["items"].([]any)[0].(record)["status"] != "restore" {
		t.Fatal("missing undo review", review)
	}
	undo["confirmation"] = review["confirmation"]
	if restored := call("undo_contact_batch", undo); restored == nil || len(restored["results"].([]any)) != 1 {
		t.Fatal("restore failed", restored)
	}
	if _, err := os.Stat(request); err != nil {
		t.Fatal("undo did not write")
	}
}

func TestContactWorkflowsCompatibility(t *testing.T) {
	var ring *pgp.KeyRing
	dir, write, call := startContactFixture(t, record{"contacts": true, "worker_contacts": true, "contact_grants": []string{"contact_details", "contact_edit", "contact_create", "groups"}}, func(_ func(string, record), r *pgp.KeyRing) { ring = r })
	response := func(id string) record { return record{"Response": record{"Contact": record{"ID": id}, "Error": nil}} }
	const card = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:u\r\nFN:Sample\r\nNOTE:Private\r\nEND:VCARD\r\n"
	write("contact_bulk.json", record{"Code": 1001, "Responses": []record{response("new")}})
	result := call("create_contacts", record{"vcards": []string{card}})
	if result == nil || len(result["paths"].([]any)) != 1 {
		t.Fatal("valid import failed", result)
	}
	capture := filepath.Join(dir, "contact_bulk.request")
	data := fixture[[]byte](t)(os.ReadFile(capture))
	if bytes.Contains(data, []byte("Private")) || !bytes.Contains(data, []byte("PRODID:")) || os.Remove(capture) != nil {
		t.Fatal("unsafe import")
	}
	batch := []string{}
	responses := []record{}
	for i := 0; i < 11; i++ {
		id := string(rune('A' + i))
		batch = append(batch, strings.Replace(card, "UID:u", "UID:"+id, 1))
		if i < 10 {
			responses = append(responses, response(id))
		}
	}
	// The mock exclusively creates each capture. The second upload fails.
	write("contact_bulk.json", record{"Code": 1001, "Responses": responses})
	partial := call("create_contacts", record{"vcards": batch})
	if partial["acknowledged"] != float64(1) || partial["total"] != float64(2) || partial["unconfirmed"].([]any)[0] != float64(2) {
		t.Fatal("partial upload lost", partial)
	}
	if string(legacyJSON("é & 🚀")) != `"\u00e9 & \ud83d\ude80"` {
		t.Fatal("non-canonical JSON")
	}
	var current struct {
		Contact struct{ Cards json.RawMessage }
	}
	if json.Unmarshal(fixture[[]byte](t)(os.ReadFile(filepath.Join(dir, "contact.json"))), &current) != nil {
		t.Fatal("malformed synthetic data")
	}
	old := sealCards(ring, "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:c1\r\nFN:Name c1\r\nEND:VCARD\r\n", "")
	item := record{"target": "c1", "before": json.RawMessage(old), "after": string(legacyCards(string(current.Contact.Cards))), "review": record{"target_name": []string{"Name c1"}, "added": []string{"NOTE:Private"}}}
	const id = "1700000000-00112233445566778899aabbccddeeff"
	text := legacyJSON([]any{"contact-recovery-v1", "fixture-owner", id, []record{item}})
	pair := legacyJSON([]string{driveWrap(ring, text, nil), driveSign(ring, text)})
	t.Setenv("VULTIMAIL_AUTH_DIR", dir)
	folder := fixture[string](t)(recoveryDirectory("fixture-owner"))
	if os.WriteFile(filepath.Join(folder, id), pair, 0600) != nil {
		t.Fatal("write recovery fixture")
	}
	review := call("undo_contact_batch", record{"snapshot_id": id})
	if review["requires_confirmation"] != true || review["items"].([]any)[0].(record)["status"] != "restore" {
		t.Fatal("legacy review failed", review)
	}
	other := "1700000001-00112233445566778899aabbccddeeff"
	if os.WriteFile(filepath.Join(folder, other), pair, 0600) != nil || call("undo_contact_batch", record{"snapshot_id": other}) != nil {
		t.Fatal("substituted recovery accepted")
	}
}

func TestContactGroupReplacementStopsBeforeRemoval(t *testing.T) {
	dir, write, call := startContactFixture(t, record{"contacts": true, "worker_contacts": true, "contact_grants": []string{"contact_details", "groups"}})
	rows := []record{
		{"ContactID": "one", "ID": "a", "Email": "old@example.invalid", "LabelIDs": []string{"grp"}},
		{"ContactID": "two", "ID": "b", "Email": "new@example.invalid", "LabelIDs": []string{}},
	}
	write("emails.json", record{"Code": 1000, "ContactEmails": rows, "Total": len(rows)})
	group := call("list_contact_groups", record{})["groups"].([]any)[0].(record)
	write("contact_label.json", record{"Code": 1001, "Responses": []record{{"ID": "other", "Response": record{"Code": 1000}}}})
	write("contact_unlabel.json", record{"Code": 1000})
	args := record{"name": group["name"], "etag": group["etag"], "path": group["path"], "members": []string{"new@example.invalid"}}
	if got := call("save_contact_group", args); got != nil {
		t.Fatal("reported successful replacement after unrelated addition")
	}
	if _, err := os.Stat(filepath.Join(dir, "contact_label.request")); err != nil {
		t.Fatal("did not exercise group addition", err)
	}
	if _, err := os.Stat(filepath.Join(dir, "contact_unlabel.request")); !os.IsNotExist(err) {
		t.Fatal("attempted removal without confirming addition")
	}
}

func TestContactDuplicatePagination(t *testing.T) {
	_, write, call := startContactFixture(t, record{"contacts": true, "worker_contacts": true, "contact_grants": []string{"contact_details"}})
	rows := []record{
		{"ContactID": "one", "Email": "alone@example.invalid"},
		{"ContactID": "two", "Email": "First@example.invalid"},
		{"ContactID": "three", "Email": "first@example.invalid"},
		{"ContactID": "four", "Email": "second@example.invalid"},
		{"ContactID": "five", "Email": "second@example.invalid"},
	}
	write("emails.json", record{"Code": 1000, "ContactEmails": rows, "Total": len(rows)})
	for offset, want := range []string{"first@example.invalid", "second@example.invalid"} {
		page := call("find_duplicate_contacts", record{"offset": offset, "limit": 1})
		items, ok := page["items"].([]any)
		if !ok || len(items) != 1 || items[0].(record)["email"] != want || page["more"] != (offset == 0) {
			t.Fatalf("unexpected page %d: %v", offset, page)
		}
	}
}

func TestContactIndexSearchBeforeDisplayLimit(t *testing.T) {
	_, write, call := startContactFixture(t, record{"contacts": true, "worker_contacts": true})
	prefix := strings.Repeat("x", 400)
	rows := []record{{"Name": prefix + " NeedLE", "Email": "ab@example.invalid", "ContactID": "private"}}
	write("emails.json", record{"Code": 1000, "ContactEmails": rows, "Total": len(rows)})
	page := call("contacts", record{"query": "needle", "limit": 1})
	items, ok := page["items"].([]any)
	if !ok || len(items) != 1 {
		t.Fatal("search omitted match beyond display limit")
	}
	if row := items[0].(record); row["name"] != prefix || row["email"] != "ab@example.invalid" || len(row) != 2 {
		t.Fatal("index search failed display or metadata boundary")
	}
}

func TestTypedContactCreate(t *testing.T) {
	dir, write, call := startContactFixture(t, record{"contacts": true, "worker_contacts": true, "contact_grants": []string{"contact_create"}})
	args := record{"name": "Lee, Test", "email": "lee@example.invalid"}
	write("contact_bulk.json", record{"Code": 1001, "Responses": []record{{"Response": record{"Code": 1000, "Contact": record{"ID": "new"}}}}})
	if got := call("create_contact", args); got["created"] != true {
		t.Fatalf("typed create: %v", got)
	}
	raw := fixture[[]byte](t)(os.ReadFile(filepath.Join(dir, "contact_bulk.request")))
	for _, want := range []string{"UID:protonlite-", "item1.EMAIL;PREF=1:lee@example.invalid"} {
		if !bytes.Contains(raw, []byte(want)) {
			t.Errorf("missing legacy card field %s", want)
		}
	}
	if err := os.Remove(filepath.Join(dir, "contact_bulk.request")); err != nil {
		t.Fatal(err)
	}
	write("contact_bulk.json", record{"Code": 1001, "Responses": []record{{"Response": record{"Code": 2001, "Error": "private"}}}})
	if got := call("create_contact", args); got["contact_error"] == nil || got["code"] != float64(2001) {
		t.Fatalf("lost category: %v", got)
	}
}

func TestGroupedContactDelete(t *testing.T) {
	dir, write, call := startContactFixture(t, record{"contacts": true, "worker_contacts": true, "contact_grants": []string{"contact_details", "contact_edit", "groups"}})
	id := call("find_duplicate_contacts", record{})["items"].([]any)[0].(record)["contacts"].([]any)[0]
	row := mailRecord(t, dir, "contact.json")
	request := record{"contact_id": id, "snapshot": call("get_contact", record{"contact_id": id})["snapshot"]}
	row["Contact"].(record)["ContactEmails"] = []record{{"ID": "a", "LabelIDs": []string{"grp"}}}
	cards := row["Contact"].(record)["Cards"].([]any)
	category := record{"Type": 0, "Signature": nil, "Data": "BEGIN:VCARD\r\nVERSION:4.0\r\nitem1.CATEGORIES:Team\r\nEND:VCARD\r\n"}
	invalid := record{"Type": 0, "Signature": nil, "Data": strings.Replace(category["Data"].(string), "item1.CATEGORIES", "FN", 1)}
	for _, bad := range [][]any{{cards[0], invalid}, {category}, {cards[0], category, category}, {category, cards[0], cards[0]}} {
		row["Contact"].(record)["Cards"] = bad
		write("contact.json", row)
		fresh := call("get_contact", record{"contact_id": id})
		if got := call("delete_contact", record{"contact_id": id, "snapshot": fresh["snapshot"]}); got["write_error"] != "contact-signature" {
			t.Fatal("bad group accepted", got)
		}
		noMailMutation(t, dir, "contact_delete")
	}
	row["Contact"].(record)["Cards"] = []any{cards[1], category, cards[0]}
	write("contact.json", row)
	if got := call("delete_contact", request); got["write_error"] != "contact-snapshot" {
		t.Fatal("stale group snapshot", got)
	}
	noMailMutation(t, dir, "contact_delete")
	request["snapshot"] = call("get_contact", record{"contact_id": id})["snapshot"]
	write("contact_delete.json", record{"Code": 1001, "Responses": []record{{"ID": "c1", "Error": nil, "Response": record{"Code": 1000, "Error": nil}}}})
	if call("delete_contact", request)["deleted"] != true {
		t.Fatal("fresh grouped contact rejected")
	}
	if ids := mailRecord(t, dir, "contact_delete.request")["IDs"].([]any); len(ids) != 1 || ids[0] != "c1" {
		t.Fatal("wrong target")
	}
}

func TestEmptyGroupDeletion(t *testing.T) {
	for _, allow := range []bool{true, false} {
		scope := record{"contacts": true, "worker_contacts": true, "contact_grants": []string{"groups", "contact_edit", "contact_details"}}
		if allow {
			scope["drive_root"] = "/"
			scope["drive_grants"] = []string{"tree", "tree_write", "upload", "download", "file_edit"}
		}
		dir, write, call := startContactFixture(t, scope)
		group := func() record { return call("list_contact_groups", record{})["groups"].([]any)[0].(record) }
		old := group()
		args := record{"service": "contact_group", "path": old["path"], "etag": old["etag"]}
		if r := call("delete_resource", args); allow && r["write_error"] != "group-members" {
			t.Fatal("nonempty group", r)
		}
		write("emails.json", record{"Code": 1000, "Total": 0, "ContactEmails": []record{}})
		if call("delete_resource", args) != nil {
			t.Fatal("stale snapshot")
		}
		args["etag"] = group()["etag"]
		args["service"] = "contacts"
		if call("delete_resource", args) != nil {
			t.Fatal("wrong resource kind")
		}
		args["service"] = "contact_group"
		noMailMutation(t, dir, "group_delete", "contact_delete")
		write("group_delete.json", record{"Code": 1000})
		write("groups_after.json", record{"Code": 1000, "Labels": []record{}})
		r := call("delete_resource", args)
		if allow {
			if r["deleted"] != true || call("delete_resource", args) != nil {
				t.Fatal("empty group delete or replay", r)
			}
		} else {
			noMailMutation(t, dir, "group_delete")
		}
		noMailMutation(t, dir, "contact_delete", "contact_unlabel")
	}
}
