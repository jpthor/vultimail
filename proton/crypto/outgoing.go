package main

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"io"
	"strings"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// Bind bounded OpenPGP streams, split packets and AES-256 key wrapping.
const streamLimit = 5 << 20

type streamInput struct {
	Action, Text, Public         string
	Data, Packet, Signature, Key []byte
}

func pgpStream(r *Request) []byte {
	var in streamInput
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
	case "signed_text", "detached_binary", "open":
	default:
		return nil
	}
	ring := requestRing(r)
	if ring == nil {
		return nil
	}
	defer ring.ClearPrivateParams()
	if in.Action == "open" {
		if len(in.Packet) == 0 || len(in.Data) == 0 || len(in.Data) > streamLimit+65536 {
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
		data, err := io.ReadAll(io.LimitReader(stream, streamLimit+1))
		defer clear(data)
		if err != nil || len(data) > streamLimit {
			return nil
		}
		result, _ := json.Marshal(data)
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
	if in.Action == "signed_text" {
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
	if len(in.Data) == 0 || len(in.Data) > streamLimit {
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
