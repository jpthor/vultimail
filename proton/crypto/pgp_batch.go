package main

import (
	"encoding/base64"
	"encoding/json"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// Bind detached verification, signing and encryption under one ephemeral
// session key. The session key never leaves the crypto library binding.
type signedBlock struct {
	Encrypted       bool
	Data, Signature string
}
type pgpBatchInput struct {
	Key, Secret64, Signer, Passphrase, Passphrase64 string
	Packet                                          []byte
	Verify                                          []signedBlock
	Sign                                            []signedBlock
	Wrap                                            []string
}
type pgpBatchOutput struct {
	Signed  []signedBlock
	Packet  []byte
	Wrapped [][]byte
}

func unlockRing(armor string, pass []byte) *pgp.KeyRing {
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

func pgpBatch(data string) []byte {
	var input pgpBatchInput
	if len(data) > 4<<20 || json.Unmarshal([]byte(data), &input) != nil {
		return nil
	}
	secret, err := base64.StdEncoding.DecodeString(input.Secret64)
	if err != nil {
		return nil
	}
	recipient := unlockRing(input.Key, secret)
	if recipient == nil {
		return nil
	}
	defer recipient.ClearPrivateParams()
	pass := []byte(input.Passphrase)
	if input.Passphrase64 != "" {
		if len(pass) > 0 {
			return nil
		}
		pass, err = base64.StdEncoding.DecodeString(input.Passphrase64)
		if err != nil {
			return nil
		}
	}
	signer := unlockRing(input.Signer, pass)
	if signer == nil {
		return nil
	}
	defer signer.ClearPrivateParams()
	var key *pgp.SessionKey
	var result pgpBatchOutput
	if len(input.Verify) > 3 || len(input.Sign) > 3 || len(input.Wrap) > 25 {
		return nil
	}
	if len(input.Packet) == 0 {
		if len(input.Verify) != 0 || len(input.Sign) == 0 {
			return nil
		}
		key, err = pgp.GenerateSessionKeyAlgo("aes256")
		if err != nil {
			return nil
		}
		defer key.Clear()
		result.Packet, err = recipient.EncryptSessionKey(key)
		if err != nil {
			return nil
		}
	} else {
		if len(input.Verify) == 0 {
			return nil
		}
		key, err = recipient.DecryptSessionKey(input.Packet)
		if err != nil {
			return nil
		}
		defer key.Clear()
		for _, part := range input.Verify {
			if part.Data == "" || part.Signature == "" {
				return nil
			}
			sig, err := pgp.NewPGPSignatureFromArmored(part.Signature)
			if err != nil {
				return nil
			}
			var plain *pgp.PlainMessage
			if !part.Encrypted {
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
		if len(input.Sign) == 0 {
			return []byte("verified")
		}
	}
	for _, public := range input.Wrap {
		k, err := pgp.NewKeyFromArmored(public)
		if err != nil || k.IsPrivate() {
			return nil
		}
		ring, err := pgp.NewKeyRing(k)
		if err != nil {
			return nil
		}
		packet, err := ring.EncryptSessionKey(key)
		if err != nil {
			return nil
		}
		result.Wrapped = append(result.Wrapped, packet)
	}
	for _, input := range input.Sign {
		text := input.Data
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
		if input.Encrypted {
			body, err := key.Encrypt(plain)
			if err != nil {
				return nil
			}
			text = base64.StdEncoding.EncodeToString(body)
		}
		result.Signed = append(result.Signed, signedBlock{Encrypted: input.Encrypted, Data: text, Signature: signature})
	}
	out, err := json.Marshal(result)
	if err != nil {
		return nil
	}
	return out
}
