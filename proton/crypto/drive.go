package main

import (
	"crypto/hmac"
	"crypto/rand"
	"crypto/sha256"
	"encoding/base64"
	"encoding/hex"
	"encoding/json"
	"unicode/utf8"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

type driveKey struct {
	Key  string
	Pass []byte
}
type driveArgs struct {
	Kind                         string
	Node, Signer                 driveKey
	Data, Name, Hash             string
	Public                       string
	External                     bool
	Names                        []string
	Packet, Block, Code, Session []byte
	Chunks                       [][]byte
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

func driveNew(q *driveArgs, parent, signer *pgp.KeyRing) []byte {
	if q.Name == "" || len(q.Name) > 2048 {
		return nil
	}
	secret := driveOpen(parent, q.Data)
	if len(secret) == 0 {
		return nil
	}
	defer clear(secret)
	h := hmac.New(sha256.New, secret)
	h.Write([]byte(q.Name))
	encrypted := driveWrap(parent, []byte(q.Name), signer)
	if encrypted == "" {
		return nil
	}
	payload := map[string]any{"Name": encrypted, "Hash": hex.EncodeToString(h.Sum(nil))}
	if q.Kind == "rename" {
		return driveJSON(payload)
	}
	pass := driveRandom()
	if len(pass) == 0 {
		return nil
	}
	defer clear(pass)
	key, err := pgp.GenerateKey("Drive", "drive@example.invalid", "x25519", 0)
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
	armored, err := locked.Armor()
	if err != nil {
		return nil
	}
	wrapped, sig := driveWrap(parent, pass, nil), driveSign(signer, pass)
	if wrapped == "" || sig == "" {
		return nil
	}
	payload["NodeKey"] = armored
	payload["NodePassphrase"] = wrapped
	payload["NodePassphraseSignature"] = sig
	if q.Kind == "folder" {
		hashKey := driveRandom()
		if len(hashKey) == 0 {
			return nil
		}
		defer clear(hashKey)
		enc := driveWrap(ring, hashKey, ring)
		if enc == "" {
			return nil
		}
		payload["NodeHashKey"] = enc
		return driveJSON(payload)
	}
	session, err := pgp.GenerateSessionKeyAlgo("aes256")
	if err != nil {
		return nil
	}
	defer clear(session.Key)
	packet, err := ring.EncryptSessionKey(session)
	if err != nil {
		return nil
	}
	signed := driveSign(ring, session.Key)
	if signed == "" {
		return nil
	}
	payload["ContentKeyPacket"] = packet
	payload["ContentKeyPacketSignature"] = signed
	return driveJSON(map[string]any{"Payload": payload, "Node": driveKey{armored, pass}, "Session": session.Key})
}

func driveBlocks(q *driveArgs, node, signer *pgp.KeyRing) []byte {
	defer clear(q.Block)
	defer clear(q.Session)
	if len(q.Block) == 0 || len(q.Block) > 5<<20 || len(q.Code) == 0 || len(q.Code) > 1024 || len(q.Session) != 32 {
		return nil
	}
	sk := pgp.NewSessionKeyFromToken(q.Session, "aes256")
	var hashes []byte
	var blocks [][]byte
	var info []map[string]any
	for pos := 0; pos < len(q.Block); pos += 4 << 20 {
		part := q.Block[pos:min(pos+(4<<20), len(q.Block))]
		plain := pgp.NewPlainMessage(part)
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
		digest := sha256.Sum256(block)
		hashes = append(hashes, digest[:]...)
		verifier := append([]byte(nil), q.Code...)
		for i := 0; i < min(len(verifier), len(block)); i++ {
			verifier[i] ^= block[i]
		}
		blocks = append(blocks, block)
		info = append(info, map[string]any{"Index": len(blocks), "Size": len(block), "EncSignature": encrypted,
			"Hash": digest[:], "Verifier": map[string]any{"Token": verifier}})
	}
	manifest := driveSign(signer, hashes)
	if manifest == "" {
		return nil
	}
	return driveJSON(map[string]any{"Blocks": blocks, "Info": info, "Signature": manifest})
}

func driveCrypto(r *Request) []byte {
	var q driveArgs
	if json.Unmarshal([]byte(r.Data), &q) != nil {
		return nil
	}
	switch q.Kind {
	case "timestamp":
		return driveJSON(pgp.GetUnixTime())
	case "encode":
		if q.Data == "" || len(q.Data) > 5<<20 {
			return nil
		}
		return []byte(base64.StdEncoding.EncodeToString([]byte(q.Data)))
	case "validate":
		if len(q.Block) == 0 || len(q.Block) > 5<<20 {
			return nil
		}
		return []byte("ok")
	case "join":
		if len(q.Chunks) == 0 || len(q.Chunks) > 999 {
			return nil
		}
		var data []byte
		for _, part := range q.Chunks {
			if len(data)+len(part) > 5<<20 {
				return nil
			}
			data = append(data, part...)
		}
		defer clear(data)
		digest := sha256.Sum256(data)
		return driveJSON(map[string]any{"base64": base64.StdEncoding.EncodeToString(data), "sha256": hex.EncodeToString(digest[:])})
	}
	node := driveRing(q.Node)
	if node == nil {
		return nil
	}
	defer node.ClearPrivateParams()
	switch q.Kind {
	case "rewrap":
		return driveRewrap(node, &q)
	case "invite":
		return driveInvitation(node, &q)
	case "open":
		plain := driveOpen(node, q.Data)
		if len(plain) == 0 || len(plain) > 8192 {
			return nil
		}
		defer clear(plain)
		return []byte(base64.StdEncoding.EncodeToString(plain))
	case "names":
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
	case "download":
		if len(q.Block) == 0 || len(q.Block) > 4<<20+65536 || len(q.Packet) == 0 {
			return nil
		}
		if q.Hash != "" {
			digest := sha256.Sum256(q.Block)
			if base64.StdEncoding.EncodeToString(digest[:]) != q.Hash {
				return nil
			}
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
	case "rename", "folder", "file", "blocks":
		signer := driveRing(q.Signer)
		if signer == nil {
			return nil
		}
		defer signer.ClearPrivateParams()
		if q.Kind == "blocks" {
			return driveBlocks(&q, node, signer)
		}
		return driveNew(&q, node, signer)
	}
	return nil
}

// On a cross-directory move Proton expects the original data packet. Bind
// its session key to the new parent using the provider's OpenPGP library.
func driveRewrap(parent *pgp.KeyRing, q *driveArgs) []byte {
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
