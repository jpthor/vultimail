//go:build vmfixture

package main

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
	"os"
	"path/filepath"
	"strings"
	"testing"
)

func mailFixture(t *testing.T) (*pgp.KeyRing, Request, string) {
	t.Helper()
	own := fixture[*pgp.Key](t)(pgp.GenerateKey("Synthetic", "fixture@example.invalid", "x25519", 0))
	t.Cleanup(func() { own.ClearPrivateParams() })
	const pass = "fixture-private-pass"
	key := fixture[*pgp.Key](t)(own.Lock([]byte(pass)))
	request := Request{Op: "outgoing", PrivateKey: fixture[string](t)(key.Armor()), Passphrase: pass}
	return fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(own)), request, fixture[string](t)(own.GetArmoredPublicKey())
}

func mailOp(t *testing.T, r Request, input outgoingInput) []byte {
	t.Helper()
	r.Data = string(fixture[[]byte](t)(json.Marshal(input)))
	return operation(&r)
}

func TestOutgoingBridge(t *testing.T) {
	own, r, _ := mailFixture(t)
	other, _, public := mailFixture(t)
	const text = "Fictional message ☃"
	body := mailOp(t, r, outgoingInput{Action: "body", Text: text})
	var result struct {
		Armored   string
		Data, Key []byte
	}
	if json.Unmarshal(body, &result) != nil || len(result.Key) != 32 {
		t.Fatal("invalid signed body")
	}
	defer clear(result.Key)
	draft := fixture[*pgp.PGPMessage](t)(pgp.NewPGPMessageFromArmored(result.Armored))
	plain := fixture[*pgp.PlainMessage](t)(own.Decrypt(draft, own, pgp.GetUnixTime()))
	if string(plain.GetBinary()) != text {
		t.Fatal("sender copy mismatch")
	}
	packet := mailOp(t, r, outgoingInput{Action: "wrap", Public: public, Key: result.Key})
	raw := fixture[[]byte](t)(base64.StdEncoding.DecodeString(string(packet)))
	plain = fixture[*pgp.PlainMessage](t)(other.Decrypt(pgp.NewPGPSplitMessage(raw, result.Data).GetPGPMessage(), own, pgp.GetUnixTime()))
	if string(plain.GetBinary()) != text {
		t.Fatal("recipient copy mismatch")
	}
	if mailOp(t, r, outgoingInput{Action: "wrap", Public: r.PrivateKey, Key: result.Key}) != nil {
		t.Fatal("accepted a private recipient key")
	}
}

func TestOutgoingAttachment(t *testing.T) {
	own, r, _ := mailFixture(t)
	text := []byte("fixture\x00☃")
	body := mailOp(t, r, outgoingInput{Action: "file", Data: text})
	var file outgoingInput
	if json.Unmarshal(body, &file) != nil || len(file.Signature) == 0 {
		t.Fatal("missing attachment")
	}
	if own.VerifyDetached(pgp.NewPlainMessage(text), pgp.NewPGPSignature(file.Signature), pgp.GetUnixTime()) != nil {
		t.Fatal("invalid signature")
	}
	file.Action = "open"
	var parsed struct{ Base64 []byte }
	if json.Unmarshal(mailOp(t, r, file), &parsed) != nil || !bytes.Equal(text, parsed.Base64) {
		t.Fatal("attachment mismatch")
	}
	file.Action = "multipart"
	file.Message = "draft-1"
	file.Name = "doc.txt"
	file.Mime = "text/plain"
	form := mailOp(t, r, file)
	if !bytes.Contains(form, []byte("KeyPackets")) || bytes.Contains(form, text) {
		t.Fatal("bad upload")
	}
	file.Action = "open"
	file.Data[len(file.Data)-1] ^= 1
	if mailOp(t, r, file) != nil {
		t.Fatal("corrupt data accepted")
	}
}

func TestOutgoingFixture(t *testing.T) {
	dir := os.Getenv("VM_RECORD_FIXTURE")
	if dir == "" {
		t.Skip("synthetic fixture directory only")
	}
	prepareOutgoing(t, dir)
}

func prepareOutgoing(t *testing.T, dir string) *pgp.KeyRing {
	t.Helper()
	t.Setenv("VM_RECORD_FIXTURE", dir)
	// Existing fixture guard requires the public test identity and private temporary directory.
	TestRecordFixture(t)
	own, r, public := mailFixture(t)
	write := func(name string, data record) {
		t.Helper()
		raw := fixture[[]byte](t)(json.Marshal(data))
		f := fixture[*os.File](t)(os.CreateTemp(dir, ".public-fixture-"))
		defer os.Remove(f.Name())
		if _, err := f.Write(raw); err != nil {
			t.Fatal(err)
		}
		if err := f.Close(); err != nil {
			t.Fatal(err)
		}
		if err := os.Rename(f.Name(), filepath.Join(dir, name+".json")); err != nil {
			t.Fatal(err)
		}
	}
	const address = "fixture@example.invalid"
	key := record{"ID": "fixture-address-key", "Active": 1, "Primary": 1, "PrivateKey": r.PrivateKey}
	addr := record{"Email": address, "Send": 1, "Status": 1, "ID": "fixture-address", "Keys": []record{key}}
	write("addresses", record{"Code": 1000, "Addresses": []record{addr}})
	write("keys", record{"Code": 1000, "RecipientType": 1, "Keys": []record{{"PublicKey": public}}})
	data := []byte("\xef\xbb\xbf" + strings.Repeat("é", 12001))
	encrypted := fixture[*pgp.PGPMessage](t)(own.Encrypt(pgp.NewPlainMessage(data), nil))
	split := fixture[*pgp.PGPSplitMessage](t)(encrypted.SplitMessage())
	write("attachment", record{"Code": 1000, "Data": split.GetBinaryDataPacket()})
	att := record{"ID": "attachment-1", "Name": "note.txt", "Size": len(data), "MIMEType": "text/plain; charset=utf-8", "KeyPackets": split.GetBinaryKeyPacket()}
	msg := fixture[*pgp.PGPMessage](t)(own.Encrypt(pgp.NewPlainMessageFromString("Forwarded fixture text"), nil))
	body := fixture[string](t)(msg.GetArmored())
	write("message", record{"Code": 1000, "Message": record{"ID": "m1", "Time": 1735689600, "Subject": "Forwarded fixture subject", "Body": body, "ToList": []record{{"Address": "reader@example.invalid"}}, "Sender": record{"Address": address}, "AddressID": "fixture-address", "LabelIDs": []string{"0"}, "Attachments": []record{att}}})
	return own
}
