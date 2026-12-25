package main

import (
	"bytes"
	"encoding/json"
	"unicode/utf8"

	"github.com/ProtonMail/go-crypto/openpgp/packet"
	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// Require the requested context on the authenticated signature. The verifier
// checks its value; also enforce the protocol's critical notation flag.
func criticalContext(sig *pgp.PGPSignature, context string) bool {
	reader := bytes.NewReader(sig.GetBinary())
	p, err := packet.Read(reader)
	signed, ok := p.(*packet.Signature)
	if !ok || err != nil || reader.Len() != 0 {
		return false
	}
	n := 0
	for _, note := range signed.Notations {
		if note.Name == "context@proton.ch" {
			if !note.IsCritical || string(note.Value) != context {
				return false
			}
			n++
		}
	}
	return n == 1
}

// No session keys or clear passphrases cross the vault boundary.
func pgpContext(ring *pgp.KeyRing, r *Request) []byte {
	if r.Expected == "" || len(r.Expected) > 128 {
		return nil
	}
	message, err := pgp.NewPGPMessageFromArmored(r.Data)
	if err != nil {
		return nil
	}
	split, err := message.SplitMessage()
	if err != nil {
		return nil
	}
	key, err := ring.DecryptSessionKey(split.GetBinaryKeyPacket())
	if err != nil {
		return nil
	}
	defer clear(key.Key)
	if len(key.Key) != 32 {
		return nil
	}
	plain, err := ring.Decrypt(message, nil, pgp.GetUnixTime())
	if err != nil {
		return nil
	}
	defer clear(plain.GetBinary())
	if len(plain.GetBinary()) == 0 || !utf8.Valid(plain.GetBinary()) {
		return nil
	}
	signature, err := pgp.NewPGPSignatureFromArmored(r.Signature)
	if err != nil {
		return nil
	}
	pub, err := pgp.NewKeyFromArmored(r.Packet)
	if err != nil || pub.IsPrivate() {
		return nil
	}
	remote, err := pgp.NewKeyRing(pub)
	if err != nil {
		return nil
	}
	secret := pgp.NewPlainMessage(key.Key)
	defer clear(secret.GetBinary())
	switch r.Op {
	case "pgp_rewrap":
		if ring.VerifyDetached(plain, signature, pgp.GetUnixTime()) != nil {
			return nil
		}
		wrapped, err := remote.EncryptSessionKey(key)
		if err != nil {
			return nil
		}
		signed, err := ring.SignDetachedWithContext(secret, pgp.NewSigningContext(r.Expected, true))
		if err != nil {
			return nil
		}
		armor, err := signed.GetArmored()
		if err != nil {
			return nil
		}
		result, _ := json.Marshal(struct {
			Signature string
			Packet    []byte
		}{armor, wrapped})
		return result
	case "pgp_countersign":
		if !criticalContext(signature, r.Expected) || remote.VerifyDetachedWithContext(secret, signature, pgp.GetUnixTime(), pgp.NewVerificationContext(r.Expected, true, 0)) != nil {
			return nil
		}
		return []byte(driveSign(ring, plain.GetBinary()))
	}
	return nil
}
