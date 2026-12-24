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
	key := fixture[*pgp.Key](t)(pgp.GenerateKey("Synthetic", "fixture@example.invalid", "x25519", 0))
	defer key.ClearPrivateParams()
	ring := fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(key))
	locked := fixture[*pgp.Key](t)(key.Lock([]byte("synthetic-pass")))
	req := Request{Op: "seal_cards", PrivateKey: fixture[string](t)(locked.Armor()), Passphrase: "synthetic-pass",
		PublicCard:  "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Zoë\r\nUID:id\r\nEND:VCARD\r\n",
		PrivateCard: "BEGIN:VCARD\r\nVERSION:4.0\r\nTEL:+1 (555) 001-0000\r\nNOTE:private\r\nUID:id\r\nEND:VCARD\r\n"}
	data := operation(&req)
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
	if string(operation(&check)) != "ok" {
		t.Fatal("valid pair rejected")
	}
	check.Data = strings.Replace(string(data), "Zoë", "Mallory", 1)
	if operation(&check) != nil {
		t.Fatal("modified public card accepted")
	}
	cards[1].Signature = cards[0].Signature
	check.Data = string(fixture[[]byte](t)(json.Marshal(cards)))
	if operation(&check) != nil {
		t.Fatal("wrong private signature accepted")
	}
	req.PrivateCard = ""
	if json.Unmarshal(operation(&req), &cards) != nil || len(cards) != 1 {
		t.Fatal("public-only card rejected")
	}
	req.Passphrase = "wrong"
	if operation(&req) != nil {
		t.Fatal("wrong passphrase accepted")
	}
	if sealCards(ring, "", req.PublicCard) != nil || sealCards(ring, req.PublicCard, strings.Repeat("x", 256<<10)) != nil {
		t.Fatal("bad input accepted")
	}
}
