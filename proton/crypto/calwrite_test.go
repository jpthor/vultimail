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
