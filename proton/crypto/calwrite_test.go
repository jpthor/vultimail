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
	requirePacketMock(t)
	locked := func(name string) string {
		k := fixture[*pgp.Key](t)(pgp.GenerateKey(name, "fixture@example.invalid", "x25519", 0))
		defer k.ClearPrivateParams()
		return fixture[string](t)(fixture[*pgp.Key](t)(k.Lock([]byte("fixture"))).Armor())
	}
	req := pgpBatchInput{Key: locked("calendar"), Signer: locked("address"),
		Secret64: base64.StdEncoding.EncodeToString([]byte("fixture")), Passphrase: "fixture",
		Sign: []signedBlock{{Data: "UID:fixture"}, {Data: "SUMMARY:private", Encrypted: true}}}
	call := func() []byte { return pgpBatch(string(fixture[[]byte](t)(json.Marshal(req)))) }
	out := call()
	var created pgpBatchOutput
	if bytes.Contains(out, []byte(req.Sign[1].Data)) || json.Unmarshal(out, &created) != nil || len(created.Packet) == 0 || len(created.Signed) != 2 {
		t.Fatal("create")
	}
	req.Packet = created.Packet
	req.Verify = created.Signed
	req.Sign[1].Data = "SUMMARY:edited"
	var edited pgpBatchOutput
	out = call()
	if bytes.Contains(out, []byte(req.Sign[1].Data)) || json.Unmarshal(out, &edited) != nil || len(edited.Packet) != 0 || len(edited.Signed) != 2 {
		t.Fatal("edit")
	}
	req.Verify = edited.Signed
	req.Sign = nil
	if string(call()) != "verified" {
		t.Fatal("previous key packet did not open edit")
	}
	req.Verify[0].Data += "!"
	if call() != nil {
		t.Fatal("bad public signature")
	}
	req.Verify[0].Data = "UID:fixture"
	req.Verify[1].Signature = req.Verify[0].Signature
	if call() != nil {
		t.Fatal("bad private signature")
	}
}

func TestCalendarGuestEnvelope(t *testing.T) {
	requirePacketMock(t)
	makeKey := func(name string) (*pgp.Key, string) {
		k := fixture[*pgp.Key](t)(pgp.GenerateKey(name, name+"@example.invalid", "x25519", 0))
		t.Cleanup(func() { k.ClearPrivateParams() })
		return k, fixture[string](t)(fixture[*pgp.Key](t)(k.Lock([]byte("fixture"))).Armor())
	}
	_, cal := makeKey("calendar")
	_, signer := makeKey("sender")
	guest, _ := makeKey("guest")
	pub := fixture[string](t)(guest.GetArmoredPublicKey())
	req := pgpBatchInput{Key: cal, Signer: signer, Secret64: base64.StdEncoding.EncodeToString([]byte("fixture")), Passphrase: "fixture",
		Sign: []signedBlock{{Data: "UID:calendar"}, {Data: "SUMMARY:secret", Encrypted: true}, {Data: "ATTENDEE:mailto:guest@example.invalid", Encrypted: true}}, Wrap: []string{pub}}
	call := func() []byte { return pgpBatch(string(fixture[[]byte](t)(json.Marshal(req)))) }
	result := call()
	var created pgpBatchOutput
	if json.Unmarshal(result, &created) != nil || len(created.Wrapped) != 1 || len(created.Signed) != 3 || bytes.Contains(result, []byte(req.Sign[2].Data)) {
		t.Fatal("invalid internal recipient data")
	}
	ring := fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(guest))
	session := fixture[*pgp.SessionKey](t)(ring.DecryptSessionKey(created.Wrapped[0]))
	defer session.Clear()
	plain := fixture[*pgp.PlainMessage](t)(session.Decrypt(fixture[[]byte](t)(base64.StdEncoding.DecodeString(created.Signed[2].Data))))
	if string(plain.GetBinary()) != req.Sign[2].Data {
		t.Fatal("recipient cannot read attendee card")
	}
	req.Verify = created.Signed
	req.Packet = created.Packet
	req.Sign = nil
	if string(call()) != "verified" {
		t.Fatal("valid prior attendees refused")
	}
	req.Verify[2].Signature = created.Signed[0].Signature
	if call() != nil {
		t.Fatal("invalid attendee signature accepted")
	}
}
