// Package main binds the Proton libraries to Blood. Drive block transfers use a separate restricted transport.
package main

/*
#include <stdint.h>
*/
import "C"
import (
	"crypto/subtle"
	"encoding/base64"
	"encoding/json"
	srp "github.com/ProtonMail/go-srp"
	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
	"unsafe"
)

func main() {}

type Request struct {
	Op                                                        string
	Password, Username, Modulus, Salt, ServerEphemeral        string
	Version                                                   int
	Expected, Proof                                           string
	PrivateKey, Passphrase, Data, Signature, Packet, Secret64 string
	Session                                                   json.RawMessage
	PublicCard, PrivateCard                                   string
}

func operation(r *Request) []byte {
	switch r.Op {
	case "dav_invite":
		return davInvite(r)
	case "contact_recovery":
		return contactRecovery(r)
	case "outgoing":
		return outgoing(r)
	case "calwrite":
		return calwrite(r.Data)
	case "drive_http":
		return driveHTTP(r)
	case "drive_crypto":
		return driveCrypto(r)
	case "proof":
		if r.Version != 4 && r.Version != 3 || r.Username == "" || r.Password == "" {
			return nil
		}
		a, err := srp.NewAuth(r.Version, r.Username, []byte(r.Password), r.Salt, r.Modulus, r.ServerEphemeral)
		if err != nil {
			return nil
		}
		p, err := a.GenerateProofs(2048)
		if err != nil {
			return nil
		}
		b, _ := json.Marshal(map[string][]byte{"ClientProof": p.ClientProof, "ClientEphemeral": p.ClientEphemeral, "Expected": p.ExpectedServerProof})
		return b
	case "confirm":
		if r.Expected != "" && subtle.ConstantTimeCompare([]byte(r.Expected), []byte(r.Proof)) == 1 {
			return []byte("ok")
		}
	case "derive":
		salt, err := base64.StdEncoding.DecodeString(r.Salt)
		if err != nil || len(salt) != 16 || r.Password == "" {
			return nil
		}
		hashed, err := srp.MailboxPassword([]byte(r.Password), salt)
		if err == nil && len(hashed) >= 31 {
			return hashed[len(hashed)-31:]
		}
	case "caladmin", "verify_cards", "seal_cards", "unlock", "decrypt", "verify", "split", "secret":
		return openPacket(r)
	case "config", "load", "persist", "enroll":
		return vault(r)
	}
	return nil
}

func openPacket(r *Request) []byte {
	pass := []byte(r.Passphrase)
	if r.Secret64 != "" {
		decoded, err := base64.StdEncoding.DecodeString(r.Secret64)
		if err != nil {
			return nil
		}
		pass = decoded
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
	if r.Op == "unlock" {
		return []byte("ok")
	}
	ring, err := pgp.NewKeyRing(unlocked)
	if err != nil {
		return nil
	}
	if r.Op == "caladmin" {
		return calendarInvitation(ring, r)
	}
	if r.Op == "verify_cards" {
		return verifyCards(ring, r.Data)
	}
	if r.Op == "seal_cards" {
		return sealCards(ring, r.PublicCard, r.PrivateCard)
	}
	var msg *pgp.PGPMessage
	if r.Op == "split" {
		pkt, err := base64.StdEncoding.DecodeString(r.Packet)
		if err != nil || len(pkt) == 0 {
			return nil
		}
		data, err := base64.StdEncoding.DecodeString(r.Data)
		if err != nil {
			return nil
		}
		msg = pgp.NewPGPSplitMessage(pkt, data).GetPGPMessage()
	} else {
		msg, err = pgp.NewPGPMessageFromArmored(r.Data)
		if err != nil {
			return nil
		}
	}
	plain, err := ring.Decrypt(msg, nil, pgp.GetUnixTime())
	if err != nil {
		return nil
	}
	if r.Op == "verify" || r.Op == "secret" {
		sig, err := pgp.NewPGPSignatureFromArmored(r.Signature)
		if err != nil || ring.VerifyDetached(plain, sig, pgp.GetUnixTime()) != nil {
			return nil
		}
	}
	if r.Op == "secret" {
		return []byte(base64.StdEncoding.EncodeToString(plain.GetBinary()))
	}
	return plain.GetBinary()
}

//export vm_auth_result
func vm_auth_result(in *C.char, n C.size_t, out *C.char, capacity C.size_t, limit C.uint64_t, overflow *unsafe.Pointer) (result C.uint64_t) {
	defer func() {
		if recover() != nil {
			result = 0
		}
	}()
	if n == 0 || n > 8<<20 || limit > 8<<20 || uint64(capacity) > uint64(limit) || overflow == nil || out == nil || in == nil {
		return 0
	}
	var req Request
	if json.Unmarshal(unsafe.Slice((*byte)(unsafe.Pointer(in)), int(n)), &req) != nil {
		return 0
	}
	b := operation(&req)
	if len(b) == 0 || len(b) > int(limit) {
		return 0
	}
	if len(b) > int(capacity) {
		*overflow = C.CBytes(b)
	} else {
		copy(unsafe.Slice((*byte)(unsafe.Pointer(out)), len(b)), b)
	}
	return C.uint64_t(len(b))
}
