package main

import (
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"unicode/utf8"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

type driveKey struct {
	Key  string
	Pass []byte
}
type driveArgs struct {
	Kind             string
	Node, Signer     driveKey
	Data, Name, Hash string
	Public           string
	Context          string
	Names            []string
	Packet, Block    []byte
}

func driveRing(node driveKey) *pgp.KeyRing {
	defer clear(node.Pass)
	if node.Key == "" || len(node.Pass) == 0 {
		return nil
	}
	key, err := pgp.NewKeyFromArmored(node.Key)
	if err != nil {
		return nil
	}
	unlocked, err := key.Unlock(node.Pass)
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

func driveOpen(ring *pgp.KeyRing, data string) []byte {
	msg, err := pgp.NewPGPMessageFromArmored(data)
	if err != nil {
		return nil
	}
	plain, err := ring.Decrypt(msg, nil, pgp.GetUnixTime())
	if err != nil {
		return nil
	}
	return plain.GetBinary()
}
func driveWrap(ring *pgp.KeyRing, plain []byte, signer *pgp.KeyRing) string {
	msg, err := ring.Encrypt(pgp.NewPlainMessage(plain), signer)
	if err != nil {
		return ""
	}
	data, err := msg.GetArmored()
	if err != nil {
		return ""
	}
	return data
}
func driveSign(ring *pgp.KeyRing, plain []byte) string {
	sig, err := ring.SignDetached(pgp.NewPlainMessage(plain))
	if err != nil {
		return ""
	}
	text, err := sig.GetArmored()
	if err != nil {
		return ""
	}
	return text
}
func driveRandom() []byte {
	var raw [32]byte
	if _, err := rand.Read(raw[:]); err != nil {
		return nil
	}
	defer clear(raw[:])
	return []byte(base64.StdEncoding.EncodeToString(raw[:]))
}
func driveJSON(v any) []byte { data, _ := json.Marshal(v); return data }

// Generate an OpenPGP key and return its locked armor, the parent-wrapped
// password, a detached signature, and the requested encrypted child key.
// Neither an unlocked key nor a plaintext session key is returned.
func pgpKeyBundle(q *driveArgs, parent, signer *pgp.KeyRing) []byte {
	if q.Name == "" || q.Data == "" || len(q.Name) > 128 || len(q.Data) > 254 {
		return nil
	}
	pass := driveRandom()
	if len(pass) == 0 {
		return nil
	}
	defer clear(pass)
	key, err := pgp.GenerateKey(q.Name, q.Data, "x25519", 0)
	if err != nil {
		return nil
	}
	defer key.ClearPrivateParams()
	ring, err := pgp.NewKeyRing(key)
	if err != nil {
		return nil
	}
	locked, err := key.Lock(pass)
	if err != nil {
		return nil
	}
	armor, err := locked.Armor()
	if err != nil {
		return nil
	}
	wrapped, sig := driveWrap(parent, pass, nil), driveSign(signer, pass)
	if wrapped == "" || sig == "" {
		return nil
	}
	fields := map[string]any{"Key": armor, "Wrapped": wrapped, "Signature": sig}
	if q.Kind == "key_with_secret" {
		value := driveRandom()
		if len(value) == 0 {
			return nil
		}
		defer clear(value)
		box := driveWrap(ring, value, ring)
		if box == "" {
			return nil
		}
		fields["Ciphertext"] = box
	} else {
		session, err := pgp.GenerateSessionKeyAlgo("aes256")
		if err != nil {
			return nil
		}
		defer session.Clear()
		packet, err := ring.EncryptSessionKey(session)
		if err != nil {
			return nil
		}
		signed := driveSign(ring, session.Key)
		if signed == "" {
			return nil
		}
		fields["Packet"] = packet
		fields["PacketSignature"] = signed
	}
	return driveJSON(fields)
}

// One OpenPGP data packet and one encrypted detached signature. The
// caller supplies the encrypted session-key packet, never its raw value.
func pgpSealPacket(q *driveArgs, node, signer *pgp.KeyRing) []byte {
	defer clear(q.Block)
	if len(q.Block) == 0 || len(q.Block) > 4<<20 || len(q.Packet) == 0 {
		return nil
	}
	sk, err := node.DecryptSessionKey(q.Packet)
	if err != nil {
		return nil
	}
	defer sk.Clear()
	plain := pgp.NewPlainMessage(q.Block)
	block, err := sk.Encrypt(plain)
	if err != nil {
		return nil
	}
	sig, err := signer.SignDetached(plain)
	if err != nil {
		return nil
	}
	encrypted := driveWrap(node, sig.GetBinary(), nil)
	if encrypted == "" {
		return nil
	}
	return driveJSON(map[string]any{"Ciphertext": block, "Signature": encrypted})
}

func driveCrypto(r *Request) []byte {
	var q driveArgs
	if json.Unmarshal([]byte(r.Data), &q) != nil {
		return nil
	}
	node := driveRing(q.Node)
	if node == nil {
		return nil
	}
	defer node.ClearPrivateParams()
	switch q.Kind {
	case "rewrap":
		return pgpRewrap(node, &q)
	case "signed_rewrap":
		return pgpSignedRewrap(node, &q)
	case "open":
		plain := driveOpen(node, q.Data)
		if len(plain) == 0 || len(plain) > 8192 {
			return nil
		}
		defer clear(plain)
		return []byte(base64.StdEncoding.EncodeToString(plain))
	case "open_many":
		if len(q.Names) > 100 {
			return nil
		}
		names := []string{}
		for _, data := range q.Names {
			plain := driveOpen(node, data)
			if len(plain) == 0 || len(plain) > 2048 || !utf8.Valid(plain) {
				return nil
			}
			names = append(names, string(plain))
		}
		return driveJSON(names)
	case "open_packet":
		if len(q.Block) == 0 || len(q.Block) > 4<<20+65536 || len(q.Packet) == 0 {
			return nil
		}
		sk, err := node.DecryptSessionKey(q.Packet)
		if err != nil {
			return nil
		}
		defer clear(sk.Key)
		plain, err := sk.Decrypt(q.Block)
		if err != nil || len(plain.GetBinary()) > 4<<20 {
			return nil
		}
		return driveJSON(plain.GetBinary())
	case "sign":
		if len(q.Block) == 0 || len(q.Block) > 65536 {
			return nil
		}
		return []byte(driveSign(node, q.Block))
	case "key_with_secret", "key_with_session", "seal_packet", "signed_envelope":
		signer := driveRing(q.Signer)
		if signer == nil {
			return nil
		}
		defer signer.ClearPrivateParams()
		if q.Kind == "signed_envelope" {
			if q.Data == "" || len(q.Data) > 2048 {
				return nil
			}
			return []byte(driveWrap(node, []byte(q.Data), signer))
		}
		if q.Kind == "seal_packet" {
			return pgpSealPacket(&q, node, signer)
		}
		return pgpKeyBundle(&q, node, signer)
	}
	return nil
}

// On a cross-directory move Proton expects the original data packet. Bind
// its session key to the new parent using the provider's OpenPGP library.
func pgpRewrap(parent *pgp.KeyRing, q *driveArgs) []byte {
	target := driveRing(q.Signer)
	if target == nil {
		return nil
	}
	defer target.ClearPrivateParams()
	message, err := pgp.NewPGPMessageFromArmored(q.Data)
	if err != nil {
		return nil
	}
	parts, err := message.SplitMessage()
	if err != nil {
		return nil
	}
	session, err := parent.DecryptSessionKey(parts.GetBinaryKeyPacket())
	if err != nil {
		return nil
	}
	defer session.Clear()
	data := parts.GetBinaryDataPacket()
	plain, err := session.Decrypt(data)
	if err != nil {
		return nil
	}
	defer clear(plain.GetBinary())
	if len(plain.GetBinary()) == 0 || len(plain.GetBinary()) > 8192 {
		return nil
	}
	packet, err := target.EncryptSessionKey(session)
	if err != nil {
		return nil
	}
	wrapped, err := pgp.NewPGPSplitMessage(packet, data).GetArmored()
	if err != nil {
		return nil
	}
	return []byte(wrapped)
}
