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
