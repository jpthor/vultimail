//go:build vmfixture

package main

import (
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

func TestDAVPhoneCard(t *testing.T) {
	var ring *pgp.KeyRing
	scope := record{"contacts": true, "contact_write": true}
	dir, write, call := startContactFixture(t, scope, func(_ func(string, record), user *pgp.KeyRing) { ring = user })
	// Real-world vCards often place UID at the end and fold long values.
	const signed = "BEGIN:VCARD\r\nVERSION:3.0\r\nPRODID:-//Synthetic//EN\r\nFN:Zoë\r\nUID:c1\r\nEND:VCARD\r\n"
	const private = "BEGIN:VCARD\r\nVERSION:3.0\r\nN:Family;Zoë;;;\r\nitem1.TEL;TYPE=CELL;TYPE=VOICE:tel:+001 (02) 5\r\n 55;ext=3\r\nitem1.X-ABLabel:Office\r\nitem2.ADR;TYPE=HOME:;;2 Main St;Town;;;\r\nBDAY:2000-11-02\r\nPHOTO;ENCODING=b;TYPE=JPEG:AABBCCDD\r\nX-SOCIALPROFILE;TYPE=Other:profile\r\nUID:c1\r\nEND:VCARD\r\n"
	store := func(cards []byte) {
		write("contact.json", record{"Code": 1000, "Contact": record{"ID": "c1", "Cards": json.RawMessage(cards)}})
	}
	write("contacts.json", record{"Code": 1000, "Total": 1, "Contacts": []record{{"ID": "c1"}}})
	valid := sealCards(ring, signed, private)
	store(valid)
	digest := func(text string) string { return fmt.Sprintf("%x", sha256.Sum256([]byte(text))) }
	req := record{"address": "fixture@example.invalid", "account_identity": digest(`["account","fixture-owner"]`)}
	snapshot := call("contact_snapshot", req)
	body := snapshot["cards"].([]any)[0].(string)
	const tel = "item1.TEL;TYPE=CELL;TYPE=VOICE:tel:+001 (02) 555;ext=3"
	if !strings.Contains(body, tel) {
		t.Fatal("lost grouped telephone")
	}
	req["uid"] = "c1"
	req["expected"] = digest(body)
	req["content"] = ""
	if call("write_contact", req)["error"] != "invalid" {
		t.Fatal("edit authorized a delete")
	}
	req["content"] = strings.Replace(body, "FN:Zoë", "FN:Zoë New", 1)
	// Never rewrite a valid private card after tampering with its signature.
	var bad []sealedCard
	if json.Unmarshal(valid, &bad) != nil {
		t.Fatal("invalid synthetic cards")
	}
	bad[1].Signature = bad[0].Signature
	store(fixture[[]byte](t)(json.Marshal(bad)))
	if call("write_contact", req)["error"] != "invalid" {
		t.Fatal("accepted wrong signature")
	}
	store(sealCards(ring, signed, strings.Replace(private, "UID:c1\r\n", "", 1)))
	if call("write_contact", req)["error"] != "invalid" {
		t.Fatal("accepted private card without UID")
	}
	store(valid)
	if response := call("write_contact", req); response["accepted"] != true {
		t.Fatal("phone edit failed", response)
	}
	raw := fixture[[]byte](t)(os.ReadFile(filepath.Join(dir, "contact_update.request")))
	var update struct{ Cards []sealedCard }
	if json.Unmarshal(raw, &update) != nil || len(update.Cards) != 2 {
		t.Fatal("expected two sealed cards")
	}
	if update.Cards[0].Type != 2 || update.Cards[1].Type != 3 || strings.Contains(string(raw), "Office") || strings.Contains(string(raw), "555;ext") {
		t.Fatal("private card was exposed")
	}
	if !strings.Contains(update.Cards[0].Data, "FN:Zoë New") || !strings.Contains(update.Cards[0].Data, "PRODID:") {
		t.Fatal("public data missing")
	}
	sealed := fixture[[]byte](t)(json.Marshal(update.Cards))
	if string(verifyCards(ring, string(sealed))) != "ok" {
		t.Fatal("signatures failed verification")
	}
	hidden := string(driveOpen(ring, update.Cards[1].Data))
	for _, field := range []string{tel, "item1.X-ABLabel:Office", "N:Family;Zoë;;;", "item2.ADR;TYPE=HOME:;;2 Main St;Town;;;", "BDAY:2000-11-02", "PHOTO;ENCODING=b;TYPE=JPEG:AABBCCDD", "X-SOCIALPROFILE;TYPE=Other:profile"} {
		if !strings.Contains(hidden, field) {
			t.Fatal("private field dropped", field)
		}
	}
}
