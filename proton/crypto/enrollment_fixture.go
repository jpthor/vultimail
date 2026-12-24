//go:build vmfixture

package main

/*
#include <stdint.h>
*/
import "C"
import (
	"crypto/rand"
	"encoding/json"
	"os"
	"unsafe"

	srp "github.com/ProtonMail/go-srp"
	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// Public signed interoperability parameter from go-srp v0.0.7 srp_test.go.
// Copyright 2019 Proton Technologies AG. See GO-SRP-LICENSE.txt.
const fixtureModulus = `-----BEGIN PGP SIGNED MESSAGE-----
Hash: SHA256

W2z5HBi8RvsfYzZTS7qBaUxxPhsfHJFZpu3Kd6s1JafNrCCH9rfvPLrfuqocxWPgWDH2R8neK7PkNvjxto9TStuY5z7jAzWRvFWN9cQhAKkdWgy0JY6ywVn22+HFpF4cYesHrqFIKUPDMSSIlWjBVmEJZ/MusD44ZT29xcPrOqeZvwtCffKtGAIjLYPZIEbZKnDM1Dm3q2K/xS5h+xdhjnndhsrkwm9U9oyA2wxzSXFL+pdfj2fOdRwuR5nW0J2NFrq3kJjkRmpO/Genq1UW+TEknIWAb6VzJJJA244K/H8cnSx2+nSNZO3bbo6Ys228ruV9A8m6DhxmS+bihN3ttQ==
-----BEGIN PGP SIGNATURE-----
Version: ProtonMail
Comment: https://protonmail.com

wl4EARYIABAFAlwB1j0JEDUFhcTpUY8mAAD8CgEAnsFnF4cF0uSHKkXa1GIa
GO86yMV4zDZEZcDSJo0fgr8A/AlupGN9EdHlsrZLmTA1vhIx+rOgxdEff28N
kvNM7qIK
=q6vu
-----END PGP SIGNATURE-----`

const enrollmentUser = "fixture@example.invalid"
const enrollmentPassword = "offline-enrollment-fixture"

type fixtureReply = map[string]any

var fixtureSRP *srp.Server
var fixtureSalt []byte
var fixturePrivate string
var fixtureFactor bool

// In-process interop peer. The synthetic identity and secret are fixed.
// Neither the vault nor the HTTP client can select a different identity.
func mockEnroll(step int, body []byte) fixtureReply {
	var req struct {
		Username, SRPSession, TwoFactorCode string
		ClientEphemeral, ClientProof        []byte
	}
	if len(body) > 0 && json.Unmarshal(body, &req) != nil {
		return nil
	}
	switch step {
	case 1:
		if req.Username != enrollmentUser || fixtureSRP != nil {
			return nil
		}
		salt := make([]byte, 10)
		if _, err := rand.Read(salt); err != nil {
			return nil
		}
		auth, err := srp.NewAuthForVerifier([]byte(enrollmentPassword), fixtureModulus, salt)
		if err != nil {
			return nil
		}
		verifier, err := auth.GenerateVerifier(2048)
		if err != nil {
			return nil
		}
		server, err := srp.NewServerFromSigned(fixtureModulus, verifier, 2048)
		if err != nil {
			return nil
		}
		challenge, err := server.GenerateChallenge()
		if err != nil {
			return nil
		}
		fixtureSRP = server
		return fixtureReply{"Code": 1000, "Version": 4, "SRPSession": "fixture-srp", "Modulus": fixtureModulus, "Salt": salt, "ServerEphemeral": challenge}
	case 2:
		if req.Username != enrollmentUser || req.SRPSession != "fixture-srp" || fixtureSRP == nil || fixtureSRP.IsCompleted() {
			return nil
		}
		proof, err := fixtureSRP.VerifyProofs(req.ClientEphemeral, req.ClientProof)
		if err != nil || !fixtureSRP.IsCompleted() {
			return nil
		}
		if os.Getenv("VM_ENROLL_WRONG_PROOF") == "1" {
			proof = []byte("incorrect-server-proof")
		}
		return fixtureReply{"Code": 1000, "UID": "fixture-uid", "AccessToken": "fixture-access", "RefreshToken": "fixture-refresh", "PasswordMode": 1, "ServerProof": proof, "2FA": fixtureReply{"Enabled": 1}}
	case 3:
		if fixtureSRP == nil || !fixtureSRP.IsCompleted() || req.TwoFactorCode != "123456" || fixtureFactor {
			return nil
		}
		fixtureFactor = true
		return fixtureReply{"Code": 1000}
	}
	if !fixtureFactor {
		return nil
	}
	switch step {
	case 4:
		if fixturePrivate == "" {
			fixtureSalt = make([]byte, 16)
			if _, err := rand.Read(fixtureSalt); err != nil {
				return nil
			}
			phrase, err := srp.MailboxPassword([]byte(enrollmentPassword), fixtureSalt)
			if err != nil || len(phrase) < 31 {
				return nil
			}
			key, err := pgp.GenerateKey("Fixture", enrollmentUser, "x25519", 0)
			if err != nil {
				return nil
			}
			defer key.ClearPrivateParams()
			locked, err := key.Lock(phrase[len(phrase)-31:])
			if err != nil {
				return nil
			}
			fixturePrivate, err = locked.Armor()
			if err != nil {
				return nil
			}
		}
		return fixtureReply{"Code": 1000, "User": fixtureReply{"ID": "fixture-owner", "Keys": []fixtureReply{{"ID": "fixture-primary", "Primary": 1, "PrivateKey": fixturePrivate}}}}
	case 5:
		return fixtureReply{"Code": 1000, "Addresses": []fixtureReply{{"ID": "fixture-address", "Status": 1, "Email": enrollmentUser}}}
	case 6:
		return fixtureReply{"Code": 1000, "KeySalts": []fixtureReply{{"ID": "fixture-primary", "KeySalt": fixtureSalt}}}
	}
	return nil
}

//export vm_fixture_enroll
func vm_fixture_enroll(step C.int, in *C.char, n C.size_t, out *C.char, capacity C.size_t) (result C.uint64_t) {
	defer func() {
		if recover() != nil {
			result = 0
		}
	}()
	if os.Getenv("VM_ENROLL_FIXTURE") != "1" || out == nil || n > 65536 || capacity > 8<<20 {
		return 0
	}
	reply := mockEnroll(int(step), unsafe.Slice((*byte)(unsafe.Pointer(in)), int(n)))
	if reply == nil {
		return 0
	}
	data, err := json.Marshal(reply)
	if err != nil || len(data) > int(capacity) {
		return 0
	}
	copy(unsafe.Slice((*byte)(unsafe.Pointer(out)), int(capacity)), data)
	return C.uint64_t(len(data))
}
