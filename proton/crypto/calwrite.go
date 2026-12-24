package main

import (
	"encoding/base64"
	"encoding/json"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// Blood supplies the validated event fields, selected calendar and signing
// address. The session key never crosses the FFI boundary.
type calWriteInput struct {
	CalendarKey, CalendarPass              string
	AddressKey, AddressPass, AddressPass64 string
	Clear, Private                         string
	Previous                               []sealedCard
	Packet                                 string
	Delete                                 bool
}

type calWriteResult struct {
	SharedEventContent []sealedCard
	SharedKeyPacket    []byte `json:",omitempty"`
}

func calendarRing(armor string, pass []byte) *pgp.KeyRing {
	defer clear(pass)
	if len(pass) == 0 {
		return nil
	}
	key, err := pgp.NewKeyFromArmored(armor)
	if err != nil {
		return nil
	}
	unlocked, err := key.Unlock(pass)
	if err != nil {
		return nil
	}
	ring, err := pgp.NewKeyRing(unlocked)
	if err != nil {
		unlocked.ClearPrivateParams()
		return nil
	}
	return ring
}

func calwrite(data string) []byte {
	var input calWriteInput
	if len(data) > 4<<20 || json.Unmarshal([]byte(data), &input) != nil {
		return nil
	}
	secret, err := base64.StdEncoding.DecodeString(input.CalendarPass)
	if err != nil {
		return nil
	}
	cal := calendarRing(input.CalendarKey, secret)
	if cal == nil {
		return nil
	}
	defer cal.ClearPrivateParams()
	pass := []byte(input.AddressPass)
	if input.AddressPass64 != "" {
		if len(pass) > 0 {
			return nil
		}
		pass, err = base64.StdEncoding.DecodeString(input.AddressPass64)
		if err != nil {
			return nil
		}
	}
	signer := calendarRing(input.AddressKey, pass)
	if signer == nil {
		return nil
	}
	defer signer.ClearPrivateParams()
	var key *pgp.SessionKey
	var result calWriteResult
	if input.Packet == "" {
		if len(input.Previous) != 0 || input.Delete {
			return nil
		}
		key, err = pgp.GenerateSessionKeyAlgo("aes256")
		if err != nil {
			return nil
		}
		defer key.Clear()
		result.SharedKeyPacket, err = cal.EncryptSessionKey(key)
		if err != nil {
			return nil
		}
	} else {
		packet, err := base64.StdEncoding.DecodeString(input.Packet)
		if err != nil || len(input.Previous) != 2 {
			return nil
		}
		key, err = cal.DecryptSessionKey(packet)
		if err != nil {
			return nil
		}
		defer key.Clear()
		for i, part := range input.Previous {
			if part.Type != i+2 || part.Data == "" || part.Signature == "" {
				return nil
			}
			sig, err := pgp.NewPGPSignatureFromArmored(part.Signature)
			if err != nil {
				return nil
			}
			var plain *pgp.PlainMessage
			if i == 0 {
				plain = pgp.NewPlainMessage([]byte(part.Data))
			} else {
				body, err := base64.StdEncoding.DecodeString(part.Data)
				if err != nil {
					return nil
				}
				plain, err = key.Decrypt(body)
				if err != nil {
					return nil
				}
			}
			defer clear(plain.GetBinary())
			if signer.VerifyDetached(plain, sig, pgp.GetUnixTime()) != nil {
				return nil
			}
		}
		if input.Delete {
			return []byte("verified")
		}
	}
	for i, text := range []string{input.Clear, input.Private} {
		if len(text) == 0 || len(text) > 131072 {
			return nil
		}
		plain := pgp.NewPlainMessage([]byte(text))
		defer clear(plain.GetBinary())
		sig, err := signer.SignDetached(plain)
		if err != nil {
			return nil
		}
		signature, err := sig.GetArmored()
		if err != nil {
			return nil
		}
		if i == 1 {
			body, err := key.Encrypt(plain)
			if err != nil {
				return nil
			}
			text = base64.StdEncoding.EncodeToString(body)
		}
		result.SharedEventContent = append(result.SharedEventContent, sealedCard{Type: i + 2, Data: text, Signature: signature})
	}
	out, err := json.Marshal(result)
	if err != nil {
		return nil
	}
	return out
}
