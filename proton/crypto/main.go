// Package main exposes the pinned Proton SRP and OpenPGP libraries to Blood.
package main

/*
#include <stdint.h>
*/
import "C"
import (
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
	Expected                                                  string
	PrivateKey, Passphrase, Data, Signature, Packet, Secret64 string
}

func operation(r *Request) []byte {
	switch r.Op {
	case "pgp_stream":
		return pgpStream(r)
	case "pgp_batch":
		return pgpBatch(r.Data)
	case "pgp_packets":
		return pgpPackets(r)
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
	case "derive":
		salt, err := base64.StdEncoding.DecodeString(r.Salt)
		if err != nil || len(salt) != 16 || r.Password == "" {
			return nil
		}
		hashed, err := srp.MailboxPassword([]byte(r.Password), salt)
		if err == nil {
			return hashed
		}
	case "pgp_rewrap", "pgp_countersign", "pgp_sign", "pgp_check", "unlock", "decrypt", "verify", "split", "secret":
		return openPacket(r)
	}
	return nil
}

func requestRing(r *Request) *pgp.KeyRing {
	if r.Secret64 == "" {
		return unlockRing(r.PrivateKey, []byte(r.Passphrase))
	}
	if r.Passphrase != "" {
		return nil
	}
	pass, err := base64.StdEncoding.DecodeString(r.Secret64)
	if err != nil {
		clear(pass)
		return nil
	}
	return unlockRing(r.PrivateKey, pass)
}

func openPacket(r *Request) []byte {
	ring := requestRing(r)
	if ring == nil {
		return nil
	}
	defer ring.ClearPrivateParams()
	if r.Op == "unlock" {
		return []byte("ok")
	}
	var err error
	if r.Op == "pgp_rewrap" || r.Op == "pgp_countersign" {
		return pgpContext(ring, r)
	}
	if r.Op == "pgp_sign" || r.Op == "pgp_check" {
		return detachedPackets(ring, r.Data, r.Op == "pgp_sign")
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
	defer clear(b)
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
