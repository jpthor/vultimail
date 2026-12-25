//go:build vmfixture

package main

import (
	"encoding/json"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

type sealedCard struct {
	Type            int
	Data, Signature string
}

// Sign the exact plaintext bytes, including CRLF and folded lines. Never
// publish the optional private text, even if encryption fails.
func sealCards(ring *pgp.KeyRing, public, private string) []byte {
	if public == "" || len(public)+len(private) > 256<<10 {
		return nil
	}
	cards := make([]sealedCard, 0, 2)
	for index, text := range []string{public, private} {
		if text == "" {
			continue
		}
		plain := pgp.NewPlainMessage([]byte(text))
		defer clear(plain.GetBinary())
		signature, err := ring.SignDetached(plain)
		if err != nil {
			return nil
		}
		armored, err := signature.GetArmored()
		if err != nil {
			return nil
		}
		if index == 1 {
			packet, err := ring.Encrypt(plain, nil)
			if err != nil {
				return nil
			}
			text, err = packet.GetArmored()
			if err != nil {
				return nil
			}
		}
		cards = append(cards, sealedCard{Type: 2 + index, Data: text, Signature: armored})
	}
	out, err := json.Marshal(cards)
	if err != nil {
		return nil
	}
	return out
}

// Both detached signatures must validate under the same active user key.
// The private section is checked before it can be replaced or removed.
func verifyCards(ring *pgp.KeyRing, data string) []byte {
	var cards []sealedCard
	if len(data) > 1048576 || json.Unmarshal([]byte(data), &cards) != nil || len(cards) < 1 || len(cards) > 2 {
		return nil
	}
	for i, card := range cards {
		if card.Type != 2+i || card.Data == "" || card.Signature == "" {
			return nil
		}
		sig, err := pgp.NewPGPSignatureFromArmored(card.Signature)
		if err != nil {
			return nil
		}
		var plain *pgp.PlainMessage
		if i == 0 {
			plain = pgp.NewPlainMessage([]byte(card.Data))
		} else {
			cipher, err := pgp.NewPGPMessageFromArmored(card.Data)
			if err != nil {
				return nil
			}
			plain, err = ring.Decrypt(cipher, nil, pgp.GetUnixTime())
			if err != nil {
				return nil
			}
		}
		defer clear(plain.GetBinary())
		if ring.VerifyDetached(plain, sig, pgp.GetUnixTime()) != nil {
			return nil
		}
	}
	return []byte("ok")
}
