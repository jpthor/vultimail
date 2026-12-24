//go:build vmfixture

package main

import (
	"encoding/json"
	"os"
	"path/filepath"
	"strings"
	"testing"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

type record = map[string]any

// Prepare only the synthetic directory created by tests/auth_fixture.py.
// No key or identity is loaded from an account or an external keyring.
func TestRecordFixture(t *testing.T) {
	dir := os.Getenv("VM_RECORD_FIXTURE")
	if dir == "" {
		t.Skip("explicit synthetic fixture directory required")
	}
	st := fixture[os.FileInfo](t)(os.Lstat(dir))
	if !filepath.IsAbs(dir) || !st.IsDir() || st.Mode().Perm() != 0700 {
		t.Fatal("expected private synthetic fixture directory")
	}
	const address = "fixture@example.invalid"
	fp := strings.Repeat("A", 40)
	data := fixture[[]byte](t)(os.ReadFile(filepath.Join(dir, "policy.json")))
	var policy record
	if json.Unmarshal(data, &policy) != nil || policy["address"] != address ||
		policy["fingerprint"] != fp || policy["token"] != strings.Repeat("a", 64) ||
		policy["user_id"] != "fixture-owner" || policy["calendar_id"] != "fixture-calendar" {
		t.Fatal("expected tests/auth_fixture.py data")
	}
	write := func(name string, v record) {
		t.Helper()
		f := fixture[*os.File](t)(os.CreateTemp(dir, ".synthetic-"))
		defer os.Remove(f.Name())
		if err := json.NewEncoder(f).Encode(v); err != nil {
			f.Close()
			t.Fatal(err)
		}
		if err := f.Close(); err != nil {
			t.Fatal(err)
		}
		if err := os.Rename(f.Name(), filepath.Join(dir, name)); err != nil {
			t.Fatal(err)
		}
	}
	key := func(id, pass string) (record, *pgp.KeyRing) {
		t.Helper()
		k := fixture[*pgp.Key](t)(pgp.GenerateKey(id, address, "x25519", 0))
		t.Cleanup(func() { k.ClearPrivateParams() })
		locked := fixture[*pgp.Key](t)(k.Lock([]byte(pass)))
		return record{"ID": id, "Primary": 1, "Active": 1, "PrivateKey": fixture[string](t)(locked.Armor())}, fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(k))
	}
	cipher := func(k *pgp.KeyRing, text string) *pgp.PGPMessage {
		return fixture[*pgp.PGPMessage](t)(k.Encrypt(pgp.NewPlainMessage([]byte(text)), nil))
	}
	signed := func(k *pgp.KeyRing, text string) (string, string) {
		packet := cipher(k, text)
		sig := fixture[*pgp.PGPSignature](t)(k.SignDetached(pgp.NewPlainMessage([]byte(text))))
		return fixture[string](t)(packet.GetArmored()), fixture[string](t)(sig.GetArmored())
	}
	const pass = "fixture-private-pass"
	person, user := key("fixture-user-key", pass)
	addr, addresses := key("fixture-address-key", "fixture-address-pass")
	calendar, events := key("fixture-calendar-key", "fixture-calendar-pass")
	addr["Token"], addr["Signature"] = signed(user, "fixture-address-pass")
	encrypted, signature := signed(addresses, "fixture-calendar-pass")
	write("users.json", record{"Code": 1000, "User": record{"ID": "fixture-owner", "Keys": []record{person}}})
	write("addresses.json", record{"Code": 1000, "Addresses": []record{{"ID": "fixture-address", "Email": address, "Status": 1, "Keys": []record{addr}}}})
	write("bootstrap.json", record{"Code": 1000, "CalendarID": "fixture-calendar",
		"Members":    []record{{"AddressID": "fixture-address", "ID": "fixture-member"}},
		"Passphrase": record{"MemberPassphrases": []record{{"MemberID": "fixture-member", "Passphrase": encrypted, "Signature": signature}}},
		"Keys":       []record{calendar}})
	write("message.json", record{"Code": 1000, "Message": record{"ID": "m1", "Sender": record{"Address": address},
		"AddressID": "fixture-address", "LabelIDs": []string{"0"}, "Subject": "Synthetic message",
		"Attachments": []record{{"Name": "one.txt", "ID": "internal-only"}}, "MIMEType": "text/html",
		"Body": fixture[string](t)(cipher(addresses, "<html><style>hidden</style><body><p>Private &amp; synthetic</p><script>hidden</script><div>Zoë</div></body></html>").GetArmored())}})
	const card = "BEGIN:VCARD\r\nVERSION:3.0\r\nUID:c1\r\nFN:Zoë & Mei\r\nEMAIL:demo@example.invalid\r\nEND:VCARD\r\n"
	write("contact.json", record{"Code": 1000, "Contact": record{"ID": "c1", "Cards": []record{{"Type": 1, "Data": fixture[string](t)(cipher(user, card).GetArmored())}}}})
	const event = "BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:-//VultiMail//DAV Fixture//EN\r\nBEGIN:VEVENT\r\nUID:e1\r\nDTSTAMP:20261224T080000Z\r\nDTSTART:20261224T100000Z\r\nDTEND:20261224T110000Z\r\nSUMMARY:Fixture meeting\r\nEND:VEVENT\r\nEND:VCALENDAR\r\n"
	split := fixture[*pgp.PGPSplitMessage](t)(cipher(events, event).SplitMessage())
	write("event.json", record{"Code": 1000, "Event": record{"ID": "e1", "CalendarID": "fixture-calendar", "SharedKeyPacket": split.GetBinaryKeyPacket(),
		"SharedEvents": []record{{"Type": 1, "Data": split.GetBinaryDataPacket()}}}})
	write("protonlite-session."+fp+".gpg", record{"version": 1, "uid": "fixture-uid", "username": address,
		"access_token": "fixture-access", "refresh_token": "fixture-refresh", "salted_key_pass": pass})
}
