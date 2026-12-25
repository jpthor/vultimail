//go:build vmfixture

package main

import (
	"bytes"
	"encoding/json"
	"strings"
	"testing"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

func TestCardSeal(t *testing.T) {
	requirePacketMock(t)
	key := fixture[*pgp.Key](t)(pgp.GenerateKey("Synthetic", "fixture@example.invalid", "x25519", 0))
	defer key.ClearPrivateParams()
	ring := fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(key))
	locked := fixture[*pgp.Key](t)(key.Lock([]byte("synthetic-pass")))
	req := sealRequest{Op: "seal_cards", PrivateKey: fixture[string](t)(locked.Armor()), Passphrase: "synthetic-pass",
		PublicCard:  "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Zoë\r\nUID:id\r\nEND:VCARD\r\n",
		PrivateCard: "BEGIN:VCARD\r\nVERSION:4.0\r\nTEL:+1 (555) 001-0000\r\nNOTE:private\r\nUID:id\r\nEND:VCARD\r\n"}
	data := testPacketVector(&req)
	var cards []sealedCard
	if bytes.Contains(data, []byte("NOTE:private")) || bytes.Contains(data, []byte("TEL:")) || json.Unmarshal(data, &cards) != nil || len(cards) != 2 {
		t.Fatal("malformed contact or exposed private data")
	}
	for i, card := range cards {
		if card.Type != i+2 {
			t.Fatal("wrong type")
		}
		expected := req.PublicCard
		plain := pgp.NewPlainMessage([]byte(card.Data))
		if i == 1 {
			cipher := fixture[*pgp.PGPMessage](t)(pgp.NewPGPMessageFromArmored(card.Data))
			plain = fixture[*pgp.PlainMessage](t)(ring.Decrypt(cipher, nil, pgp.GetUnixTime()))
			expected = req.PrivateCard
		}
		sig := fixture[*pgp.PGPSignature](t)(pgp.NewPGPSignatureFromArmored(card.Signature))
		if string(plain.GetBinary()) != expected || ring.VerifyDetached(plain, sig, pgp.GetUnixTime()) != nil {
			t.Fatal("detached signature or plaintext mismatch")
		}
	}
	check := req
	check.Op = "verify_cards"
	check.Data = string(data)
	if string(testPacketVector(&check)) != "ok" {
		t.Fatal("valid pair rejected")
	}
	check.Data = strings.Replace(string(data), "Zoë", "Mallory", 1)
	if testPacketVector(&check) != nil {
		t.Fatal("modified public card accepted")
	}
	cards[1].Signature = cards[0].Signature
	check.Data = string(fixture[[]byte](t)(json.Marshal(cards)))
	if testPacketVector(&check) != nil {
		t.Fatal("wrong private signature accepted")
	}
	req.PrivateCard = ""
	if json.Unmarshal(testPacketVector(&req), &cards) != nil || len(cards) != 1 {
		t.Fatal("public-only card rejected")
	}
	req.Passphrase = "wrong"
	if testPacketVector(&req) != nil {
		t.Fatal("wrong passphrase accepted")
	}
	if sealCards(ring, "", req.PublicCard) != nil || sealCards(ring, req.PublicCard, strings.Repeat("x", 256<<10)) != nil {
		t.Fatal("bad input accepted")
	}
}

// Translate reference card vectors to generic packet operations. The actual
// Blood card mapping is exercised separately by TestContactWorkflows.
type sealRequest struct{ Op, PrivateKey, Passphrase, PublicCard, PrivateCard, Data string }

func testPacketVector(v *sealRequest) []byte {
	r := Request{PrivateKey: v.PrivateKey, Passphrase: v.Passphrase}
	if v.Op == "verify_cards" {
		var cards []sealedCard
		if json.Unmarshal([]byte(v.Data), &cards) != nil {
			return nil
		}
		var parts []signedBlock
		for _, c := range cards {
			parts = append(parts, signedBlock{c.Type == 3, c.Data, c.Signature})
		}
		b, _ := json.Marshal(parts)
		r.Op, r.Data = "pgp_check", string(b)
		return operation(&r)
	}
	parts := []signedBlock{{Data: v.PublicCard}}
	if v.PrivateCard != "" {
		parts = append(parts, signedBlock{Encrypted: true, Data: v.PrivateCard})
	}
	b, _ := json.Marshal(parts)
	r.Op, r.Data = "pgp_sign", string(b)
	if json.Unmarshal(operation(&r), &parts) != nil {
		return nil
	}
	var cards []sealedCard
	for i, p := range parts {
		cards = append(cards, sealedCard{2 + i, p.Data, p.Signature})
	}
	b, _ = json.Marshal(cards)
	return b
}
