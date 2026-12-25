package main

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"io"
	"strings"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// A local codec and OpenPGP bridge. Blood chooses the address, route,
// permission and whether a recipient ever receives a clear session key.
const mailFileLimit = 5 << 20

type outgoingInput struct {
	Action, Text, Public         string
	Data, Packet, Signature, Key []byte
}

func outgoing(r *Request) []byte {
	var in outgoingInput
	if json.Unmarshal([]byte(r.Data), &in) != nil {
		return nil
	}
	defer clear(in.Data)
	defer clear(in.Key)
	switch in.Action {
	case "wrap":
		if len(in.Key) != 32 || !strings.HasPrefix(in.Public, "-----BEGIN PGP PUBLIC KEY BLOCK-----") {
			return nil
		}
		key, err := pgp.NewKeyFromArmored(in.Public)
		if err != nil || key.IsPrivate() || !key.CanEncrypt() {
			return nil
		}
		ring, err := pgp.NewKeyRing(key)
		if err != nil {
			return nil
		}
		sk := pgp.NewSessionKeyFromToken(in.Key, "aes256")
		defer sk.Clear()
		packet, err := ring.EncryptSessionKey(sk)
		if err != nil {
			return nil
		}
		return []byte(base64.StdEncoding.EncodeToString(packet))
	case "body", "file", "open":
	default:
		return nil
	}
	pass := []byte(r.Passphrase)
	if r.Secret64 != "" {
		var err error
		pass, err = base64.StdEncoding.DecodeString(r.Secret64)
		if err != nil {
			return nil
		}
	}
	defer clear(pass)
	if len(pass) == 0 {
		return nil
	}
	key, err := pgp.NewKeyFromArmored(r.PrivateKey)
	if err != nil {
		return nil
	}
	unlocked, err := key.Unlock(pass)
	if err != nil {
		return nil
	}
	defer unlocked.ClearPrivateParams()
	ring, err := pgp.NewKeyRing(unlocked)
	if err != nil {
		return nil
	}
	if in.Action == "open" {
		if len(in.Packet) == 0 || len(in.Data) == 0 || len(in.Data) > mailFileLimit+65536 {
			return nil
		}
		sk, err := ring.DecryptSessionKey(in.Packet)
		if err != nil {
			return nil
		}
		defer sk.Clear()
		stream, err := sk.DecryptStream(bytes.NewReader(in.Data), nil, pgp.GetUnixTime())
		if err != nil {
			return nil
		}
		// Read to authenticated EOF before exposing bytes. Oversized expanded
		// packets are dropped instead of being buffered unboundedly.
		data, err := io.ReadAll(io.LimitReader(stream, mailFileLimit+1))
		defer clear(data)
		if err != nil || len(data) > mailFileLimit {
			return nil
		}
		result, _ := json.Marshal(map[string]any{"base64": data})
		return result
	}
	sk, err := pgp.GenerateSessionKeyAlgo("aes256")
	if err != nil {
		return nil
	}
	defer sk.Clear()
	packet, err := ring.EncryptSessionKey(sk)
	if err != nil {
		return nil
	}
	if in.Action == "body" {
		if len(in.Text) > 100000 {
			return nil
		}
		plain := pgp.NewPlainMessageFromString(in.Text)
		defer clear(plain.GetBinary())
		data, err := sk.EncryptAndSign(plain, ring)
		if err != nil {
			return nil
		}
		armored, err := pgp.NewPGPSplitMessage(packet, data).GetArmored()
		if err != nil {
			return nil
		}
		result, _ := json.Marshal(map[string]any{"Armored": armored, "Data": data, "Key": sk.GetBase64Key()})
		return result
	}
	if len(in.Data) == 0 || len(in.Data) > mailFileLimit {
		return nil
	}
	plain := pgp.NewPlainMessage(in.Data)
	defer clear(plain.GetBinary())
	encrypted, err := sk.Encrypt(plain)
	if err != nil {
		return nil
	}
	sig, err := ring.SignDetached(plain)
	if err != nil {
		return nil
	}
	result, _ := json.Marshal(map[string]any{"Data": encrypted, "Packet": packet, "Signature": sig.GetBinary(), "Key": sk.GetBase64Key()})
	return result
}
