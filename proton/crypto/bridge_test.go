//go:build vmfixture

// All storage calls require the isolated in-process test backend. No external
// keyring, credential helper, user account or network transport is involved.
package main

import (
	"bytes"
	"encoding/base64"
	"os"
	"path/filepath"
	"testing"

	srp "github.com/ProtonMail/go-srp"
	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

func fixture[T any](t *testing.T) func(T, error) T {
	return func(value T, err error) T {
		t.Helper()
		if err != nil {
			t.Fatal(err)
		}
		return value
	}
}

func TestPacketBridge(t *testing.T) {
	key := fixture[*pgp.Key](t)(pgp.GenerateKey("Synthetic", "fixture@example.invalid", "x25519", 0))
	defer key.ClearPrivateParams()
	ring := fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(key))
	pass := "fixture-only"
	locked := fixture[*pgp.Key](t)(key.Lock([]byte(pass)))
	armored := fixture[string](t)(locked.Armor())
	plain := []byte("Synthetic attachment\x00\r\n☃")
	msg := pgp.NewPlainMessage(plain)
	cipher := fixture[*pgp.PGPMessage](t)(ring.Encrypt(msg, nil))
	sig := fixture[*pgp.PGPSignature](t)(ring.SignDetached(msg))
	req := Request{Op: "unlock", PrivateKey: armored, Passphrase: pass}
	if string(operation(&req)) != "ok" {
		t.Fatal("fixture key unlock rejected")
	}
	req.Op = "decrypt"
	req.Data = fixture[string](t)(cipher.GetArmored())
	if !bytes.Equal(operation(&req), plain) {
		t.Fatal("armored round trip failed")
	}
	req.Op = "verify"
	req.Signature = fixture[string](t)(sig.GetArmored())
	if !bytes.Equal(operation(&req), plain) {
		t.Fatal("valid detached signature rejected")
	}
	other := fixture[*pgp.PGPSignature](t)(ring.SignDetached(pgp.NewPlainMessage([]byte("different"))))
	req.Signature = fixture[string](t)(other.GetArmored())
	if operation(&req) != nil {
		t.Fatal("wrong detached signature accepted")
	}
	req.Signature = "invalid"
	if operation(&req) != nil {
		t.Fatal("invalid signature accepted")
	}
	parts := fixture[*pgp.PGPSplitMessage](t)(cipher.SplitMessage())
	req.Op = "split"
	req.Packet = base64.StdEncoding.EncodeToString(parts.GetBinaryKeyPacket())
	data := bytes.Clone(parts.GetBinaryDataPacket())
	req.Data = base64.StdEncoding.EncodeToString(data)
	if !bytes.Equal(operation(&req), plain) {
		t.Fatal("split packet round trip failed")
	}
	data[len(data)-1] ^= 1
	req.Data = base64.StdEncoding.EncodeToString(data)
	if operation(&req) != nil {
		t.Fatal("modified data packet accepted")
	}
	req.Op = "unlock"
	req.Passphrase = "other"
	if operation(&req) != nil {
		t.Fatal("incorrect fixture passphrase accepted")
	}
}

func TestMailboxDerivationAndConfirmation(t *testing.T) {
	salt := []byte("0123456789abcdef")
	r := Request{Op: "derive", Password: "synthetic-password", Salt: base64.StdEncoding.EncodeToString(salt)}
	reference := fixture[[]byte](t)(srp.MailboxPassword([]byte(r.Password), salt))
	if !bytes.Equal(operation(&r), reference[len(reference)-31:]) {
		t.Fatal("mailbox derivation mismatch")
	}
	for _, v := range []string{"", "!", base64.StdEncoding.EncodeToString(salt[:15])} {
		r.Salt = v
		if operation(&r) != nil {
			t.Fatal("bad salt accepted")
		}
	}
	for _, pair := range [][2]string{{"", ""}, {"", "test"}, {"a", "b"}, {"same", "same"}} {
		got := operation(&Request{Op: "confirm", Expected: pair[0], Proof: pair[1]})
		if (string(got) == "ok") != (pair[0] != "" && pair[0] == pair[1]) {
			t.Fatal("bad confirmation decision")
		}
	}
}

func TestFixtureVault(t *testing.T) {
	if os.Geteuid() == 0 {
		if operation(&Request{Op: "config"}) != nil {
			t.Fatal("root process accepted")
		}
		t.Skip("owner vault requires an unprivileged process")
	}
	dir := t.TempDir()
	if err := os.Chmod(dir, 0700); err != nil {
		t.Fatal(err)
	}
	t.Setenv("VULTIMAIL_AUTH_DIR", dir)
	policy := []byte(`{"Fingerprint":"0000000000000000000000000000000000000000"}`)
	if err := os.WriteFile(filepath.Join(dir, "policy.json"), policy, 0600); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() {
		if lock != nil {
			lock.Close()
		}
		root, sessionPath, lock = "", "", nil
	})
	if !bytes.Equal(operation(&Request{Op: "config"}), policy) {
		t.Fatal("fixture policy rejected")
	}
	load := Request{Op: "load"}
	if operation(&load) != nil {
		t.Fatal("new directory had data")
	}
	first := []byte(`{"uid":"fixture-uid","generation":1}`)
	second := []byte(`{"uid":"fixture-uid","generation":2}`)
	enroll := Request{Op: "enroll", Session: first}
	if string(operation(&enroll)) != "ok" || !bytes.Equal(operation(&load), first) {
		t.Fatal("initial fixture write failed")
	}
	enroll.Session = second
	if operation(&enroll) != nil || !bytes.Equal(operation(&load), first) {
		t.Fatal("duplicate enrollment clobbered fixture")
	}
	if string(operation(&Request{Op: "persist", Session: second})) != "ok" || !bytes.Equal(operation(&load), second) {
		t.Fatal("fixture update failed")
	}
	if operation(&Request{Op: "persist", Session: []byte("{}")}) != nil || !bytes.Equal(operation(&load), second) {
		t.Fatal("failed write changed fixture")
	}
}
