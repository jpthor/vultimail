//go:build vmfixture

package main

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"testing"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

func TestCalendarSeal(t *testing.T) {
	locked := func(name string) string {
		k := fixture[*pgp.Key](t)(pgp.GenerateKey(name, "fixture@example.invalid", "x25519", 0))
		defer k.ClearPrivateParams()
		return fixture[string](t)(fixture[*pgp.Key](t)(k.Lock([]byte("fixture"))).Armor())
	}
	req := calWriteInput{CalendarKey: locked("calendar"), AddressKey: locked("address"),
		CalendarPass: base64.StdEncoding.EncodeToString([]byte("fixture")), AddressPass: "fixture",
		Clear: "UID:fixture", Private: "SUMMARY:private"}
	call := func() []byte { return calwrite(string(fixture[[]byte](t)(json.Marshal(req)))) }
	out := call()
	var created calWriteResult
	if bytes.Contains(out, []byte(req.Private)) || json.Unmarshal(out, &created) != nil || len(created.SharedKeyPacket) == 0 || len(created.SharedEventContent) != 2 {
		t.Fatal("create")
	}
	req.Packet = base64.StdEncoding.EncodeToString(created.SharedKeyPacket)
	req.Previous = created.SharedEventContent
	req.Private = "SUMMARY:edited"
	var edited calWriteResult
	out = call()
	if bytes.Contains(out, []byte(req.Private)) || json.Unmarshal(out, &edited) != nil || len(edited.SharedKeyPacket) != 0 || len(edited.SharedEventContent) != 2 {
		t.Fatal("edit")
	}
	req.Previous = edited.SharedEventContent
	req.Delete = true
	if string(call()) != "verified" {
		t.Fatal("previous key packet did not open edit")
	}
	req.Previous[0].Data += "!"
	if call() != nil {
		t.Fatal("bad public signature")
	}
	req.Previous[0].Data = req.Clear
	req.Previous[1].Signature = req.Previous[0].Signature
	if call() != nil {
		t.Fatal("bad private signature")
	}
}

func TestCalendarGuestEnvelope(t *testing.T) {
	makeKey := func(name string) (*pgp.Key, string) {
		k := fixture[*pgp.Key](t)(pgp.GenerateKey(name, name+"@example.invalid", "x25519", 0))
		t.Cleanup(func() { k.ClearPrivateParams() })
		return k, fixture[string](t)(fixture[*pgp.Key](t)(k.Lock([]byte("fixture"))).Armor())
	}
	_, cal := makeKey("calendar")
	_, signer := makeKey("sender")
	guest, _ := makeKey("guest")
	pub := fixture[string](t)(guest.GetArmoredPublicKey())
	req := calWriteInput{CalendarKey: cal, AddressKey: signer, CalendarPass: base64.StdEncoding.EncodeToString([]byte("fixture")), AddressPass: "fixture",
		Clear: "UID:calendar", Private: "SUMMARY:secret", AttendeeCard: "ATTENDEE:mailto:guest@example.invalid",
		InvitedKeys: []struct{ Email, Public string }{{"guest@example.invalid", pub}}}
	call := func() []byte { return calwrite(string(fixture[[]byte](t)(json.Marshal(req)))) }
	result := call()
	var created calWriteResult
	if json.Unmarshal(result, &created) != nil || len(created.AddedProtonAttendees) != 1 || len(created.AttendeesEventContent) != 1 || bytes.Contains(result, []byte(req.AttendeeCard)) {
		t.Fatal("invalid internal recipient data")
	}
	ring := fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(guest))
	session := fixture[*pgp.SessionKey](t)(ring.DecryptSessionKey(created.AddedProtonAttendees[0].AddressKeyPacket))
	defer session.Clear()
	plain := fixture[*pgp.PlainMessage](t)(session.Decrypt(fixture[[]byte](t)(base64.StdEncoding.DecodeString(created.AttendeesEventContent[0].Data))))
	if string(plain.GetBinary()) != req.AttendeeCard {
		t.Fatal("recipient cannot read attendee card")
	}
	req.Previous = created.SharedEventContent
	req.PreviousAttendees = created.AttendeesEventContent
	req.Packet = base64.StdEncoding.EncodeToString(created.SharedKeyPacket)
	req.Delete = true
	if string(call()) != "verified" {
		t.Fatal("valid prior attendees refused")
	}
	req.PreviousAttendees[0].Signature = created.SharedEventContent[0].Signature
	if call() != nil {
		t.Fatal("invalid attendee signature accepted")
	}
}
