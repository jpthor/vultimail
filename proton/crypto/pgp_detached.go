package main

import (
	"encoding/json"
	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// A batch uses one unlocked key for every detached signature. Each
// encrypted part is a complete armored message with its own key packet.
func detachedPackets(ring *pgp.KeyRing, data string, sign bool) []byte {
	var parts []signedBlock
	if len(data) > 4<<20 || json.Unmarshal([]byte(data), &parts) != nil || len(parts) == 0 || len(parts) > 3 {
		return nil
	}
	for i := range parts {
		p := &parts[i]
		if p.Data == "" {
			return nil
		}
		if sign {
			plain := pgp.NewPlainMessage([]byte(p.Data))
			defer clear(plain.GetBinary())
			sig, err := ring.SignDetached(plain)
			if err != nil {
				return nil
			}
			p.Signature, err = sig.GetArmored()
			if err != nil {
				return nil
			}
			if p.Encrypted {
				msg, err := ring.Encrypt(plain, nil)
				if err != nil {
					return nil
				}
				p.Data, err = msg.GetArmored()
				if err != nil {
					return nil
				}
			}
			continue
		}
		sig, err := pgp.NewPGPSignatureFromArmored(p.Signature)
		if err != nil {
			return nil
		}
		var plain *pgp.PlainMessage
		if p.Encrypted {
			msg, err := pgp.NewPGPMessageFromArmored(p.Data)
			if err != nil {
				return nil
			}
			plain, err = ring.Decrypt(msg, nil, pgp.GetUnixTime())
			if err != nil {
				return nil
			}
		} else {
			plain = pgp.NewPlainMessage([]byte(p.Data))
		}
		defer clear(plain.GetBinary())
		if ring.VerifyDetached(plain, sig, pgp.GetUnixTime()) != nil {
			return nil
		}
	}
	if !sign {
		return []byte("ok")
	}
	out, _ := json.Marshal(parts)
	return out
}
