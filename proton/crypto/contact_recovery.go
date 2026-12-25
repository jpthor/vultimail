package main

/*
#include <stdint.h>
*/
import "C"
import (
	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
	"unsafe"
)

// Bind the two Proton library operations with binary spans. Never expose
// decrypted data before the attached or detached signature is verified.
//
//export vm_auth_signed_packet
func vm_auth_signed_packet(key *C.char, kn C.size_t, pass *C.char, pn C.size_t, packet *C.char, n C.size_t, signature *C.char, sn C.size_t, seal C.uint64_t, out *C.char, capacity C.size_t) (used C.uint64_t) {
	defer func() {
		if recover() != nil {
			used = 0
		}
	}()
	if kn == 0 || kn > 1<<20 || pn == 0 || pn > 8192 || n == 0 || n > 18000000 || sn > 1<<20 || capacity == 0 || capacity > 18000000 {
		return 0
	}
	ring := driveRing(driveKey{Key: C.GoStringN(key, C.int(kn)), Pass: C.GoBytes(unsafe.Pointer(pass), C.int(pn))})
	if ring == nil {
		return 0
	}
	defer ring.ClearPrivateParams()
	var result []byte
	if seal == 1 && sn == 0 {
		result = []byte(driveWrap(ring, unsafe.Slice((*byte)(unsafe.Pointer(packet)), int(n)), ring))
	} else if seal == 0 {
		msg, err := pgp.NewPGPMessageFromArmored(C.GoStringN(packet, C.int(n)))
		if err != nil {
			return 0
		}
		verifier := ring
		if sn != 0 {
			verifier = nil
		}
		plain, err := ring.Decrypt(msg, verifier, pgp.GetUnixTime())
		if err != nil {
			return 0
		}
		result = plain.GetBinary()
		defer clear(result)
		if sn != 0 {
			sig, err := pgp.NewPGPSignatureFromArmored(C.GoStringN(signature, C.int(sn)))
			if err != nil || ring.VerifyDetached(plain, sig, pgp.GetUnixTime()) != nil {
				return 0
			}
		}
	}
	if len(result) > int(capacity) {
		return 0
	}
	return C.uint64_t(copy(unsafe.Slice((*byte)(unsafe.Pointer(out)), int(capacity)), result))
}
