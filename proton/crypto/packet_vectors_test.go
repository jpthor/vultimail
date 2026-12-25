//go:build vmfixture

package main

import (
	"bytes"
	"context"
	"encoding/json"
	"os"
	"os/exec"
	"path/filepath"
	"testing"
	"time"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// These wire types describe synthetic vectors only. The mock owner runs the
// same packet dispatch as the production owner without opening a real vault.
type Request struct {
	Op                       string `json:"op"`
	PrivateKey, Passphrase   string
	Data, Signature, Packet  string
	Expected, Password, Salt string
}

type streamInput struct {
	Action, Text, Public         string
	Data, Packet, Signature, Key []byte
}
type signedBlock struct {
	Encrypted       bool
	Data, Signature string
}
type pgpBatchInput struct {
	Key, Secret64, Signer, Passphrase, Passphrase64 string
	Packet                                          []byte
	Verify, Sign                                    []signedBlock
	Wrap                                            []string
}
type pgpBatchOutput struct {
	Signed  []signedBlock
	Packet  []byte
	Wrapped [][]byte
}

func requirePacketMock(t *testing.T) {
	t.Helper()
	if os.Getenv("VULTIMAIL_AUTH_MOCK_BIN") == "" {
		t.Skip("mock-linked owner required")
	}
}

func operation(r *Request) []byte {
	bin := os.Getenv("VULTIMAIL_AUTH_MOCK_BIN")
	if !filepath.IsAbs(bin) || filepath.Base(bin) != "vultimail-auth-mock" {
		panic("invalid packet fixture path")
	}
	info, err := os.Lstat(bin)
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0111 == 0 {
		panic("invalid packet fixture binary")
	}
	input, err := json.Marshal(r)
	if err != nil {
		panic(err)
	}
	defer clear(input)
	ctx, cancel := context.WithTimeout(context.Background(), 15*time.Second)
	defer cancel()
	cmd := exec.CommandContext(ctx, bin, "--fixture-packet")
	cmd.Env = []string{}
	cmd.Stdin = bytes.NewReader(input)
	out, err := cmd.Output()
	if err != nil {
		// A crash, timeout or missing executable cannot count as a rejected vector.
		if exit, ok := err.(*exec.ExitError); ok && exit.ExitCode() == 1 && len(out) == 0 && len(exit.Stderr) == 0 {
			return nil
		}
		panic("packet fixture execution failed")
	}
	if len(out) == 0 {
		panic("empty packet fixture success")
	}
	return out
}

func pgpBatch(data string) []byte { return operation(&Request{Op: "pgp_batch", Data: data}) }

// Independent upstream primitives for generating inputs and checking outputs.
const packetFixturePass = "synthetic-packet-pass"

func lockedFixtureKey(t *testing.T, key *pgp.Key) string {
	t.Helper()
	locked := fixture[*pgp.Key](t)(key.Lock([]byte(packetFixturePass)))
	return fixture[string](t)(locked.Armor())
}

type driveKey struct {
	Key  string
	Pass []byte
}

func driveRing(node driveKey) *pgp.KeyRing {
	defer clear(node.Pass)
	key, err := pgp.NewKeyFromArmored(node.Key)
	if err != nil {
		return nil
	}
	plain, err := key.Unlock(node.Pass)
	if err != nil {
		return nil
	}
	ring, err := pgp.NewKeyRing(plain)
	if err != nil {
		plain.ClearPrivateParams()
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
func driveJSON(v any) []byte { data, _ := json.Marshal(v); return data }
