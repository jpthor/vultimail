// Package main exposes a scoped ABI to the pinned Proton libraries. Blood
// chooses the sequence of operations. No Go pointer crosses the boundary.
package main

/*
#include <stdint.h>
#include <stddef.h>
*/
import "C"

import (
	"bytes"
	"crypto/rand"
	"encoding/base64"
	"encoding/json"
	"io"
	"runtime/cgo"
	"sync"
	"unicode/utf8"
	"unsafe"

	"github.com/ProtonMail/go-crypto/openpgp/packet"
	srp "github.com/ProtonMail/go-srp"
	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

func main() {}

const (
	maxValues     = 4096
	maxValueBytes = 18_000_000
	maxScopeBytes = 96 << 20
)

type bindingScope struct {
	mu     sync.Mutex
	values []any
	total  int
	closed bool
}

// Bad scopes, invalid ids, type mismatches and upstream panics must never
// unwind through C. Every exported function returns zero on such a failure.
func bindingBarrier() { _ = recover() }

func loadScope(p C.uint64_t) *bindingScope {
	s := cgo.Handle(p).Value().(*bindingScope)
	s.mu.Lock()
	if s.closed {
		s.mu.Unlock()
		panic("closed scope")
	}
	return s
}

// Release every accessible secret even if one upstream cleanup panics.
func eraseObject(value any) {
	defer bindingBarrier()
	switch v := value.(type) {
	case []byte:
		clear(v)
	case *pgp.Key:
		v.ClearPrivateParams()
	case *pgp.KeyRing:
		v.ClearPrivateParams()
	case *pgp.SessionKey:
		v.Clear()
	case *pgp.PlainMessage:
		clear(v.GetBinary())
	case *pgp.PGPMessage:
		clear(v.GetBinary())
	case *pgp.PGPSplitMessage:
		clear(v.GetBinaryDataPacket())
		clear(v.GetBinaryKeyPacket())
	case *pgp.PGPSignature:
		clear(v.GetBinary())
	case *srp.Auth:
		clear(v.HashedPassword)
		clear(v.Modulus)
		clear(v.ServerEphemeral)
		*v = srp.Auth{}
	case *srp.Proofs:
		clear(v.ClientProof)
		clear(v.ClientEphemeral)
		clear(v.ExpectedServerProof)
		*v = srp.Proofs{}
	}
}

func (s *bindingScope) put(value any, err error) C.uint64_t {
	if err != nil || value == nil || len(s.values) >= maxValues {
		eraseObject(value)
		return 0
	}
	if data, ok := value.([]byte); ok {
		if len(data) > maxValueBytes || len(data) > maxScopeBytes-s.total {
			clear(data)
			return 0
		}
		s.total += len(data)
	}
	s.values = append(s.values, value)
	return C.uint64_t(len(s.values))
}

func (s *bindingScope) text(value string, err error) C.uint64_t {
	if err != nil || len(value) > maxValueBytes {
		return 0
	}
	return s.put([]byte(value), nil)
}

func (s *bindingScope) get(id C.uint64_t) any {
	if id == 0 || id > C.uint64_t(len(s.values)) {
		panic("invalid handle")
	}
	return s.values[id-1]
}
func (s *bindingScope) data(id C.uint64_t) []byte       { return s.get(id).([]byte) }
func (s *bindingScope) str(id C.uint64_t) string        { return string(s.data(id)) }
func (s *bindingScope) key(id C.uint64_t) *pgp.Key      { return s.get(id).(*pgp.Key) }
func (s *bindingScope) ring(id C.uint64_t) *pgp.KeyRing { return s.get(id).(*pgp.KeyRing) }
func (s *bindingScope) optionalRing(id C.uint64_t) *pgp.KeyRing {
	if id == 0 {
		return nil
	}
	return s.ring(id)
}
func (s *bindingScope) plain(id C.uint64_t) *pgp.PlainMessage { return s.get(id).(*pgp.PlainMessage) }
func (s *bindingScope) sig(id C.uint64_t) *pgp.PGPSignature   { return s.get(id).(*pgp.PGPSignature) }
func (s *bindingScope) session(id C.uint64_t) *pgp.SessionKey { return s.get(id).(*pgp.SessionKey) }
func bindingBool(ok bool) C.uint64_t {
	if ok {
		return 1
	}
	return 0
}

//export vm_auth_create
func vm_auth_create() C.uint64_t {
	defer bindingBarrier()
	return C.uint64_t(cgo.NewHandle(&bindingScope{}))
}

//export vm_auth_drop
func vm_auth_drop(p C.uint64_t) {
	defer bindingBarrier()
	s := loadScope(p)
	defer s.mu.Unlock()
	s.closed = true
	cgo.Handle(p).Delete()
	for i := len(s.values) - 1; i >= 0; i-- {
		eraseObject(s.values[i])
		s.values[i] = nil
	}
	s.values = nil
}

//export vm_auth_value
func vm_auth_value(p C.uint64_t, input *C.char, n C.size_t) C.uint64_t {
	defer bindingBarrier()
	if n > maxValueBytes || (n != 0 && input == nil) {
		return 0
	}
	s := loadScope(p)
	defer s.mu.Unlock()
	b := make([]byte, int(n))
	copy(b, unsafe.Slice((*byte)(unsafe.Pointer(input)), int(n)))
	return s.put(b, nil)
}

//export vm_auth_size
func vm_auth_size(p, id C.uint64_t) C.uint64_t {
	defer bindingBarrier()
	s := loadScope(p)
	defer s.mu.Unlock()
	return C.uint64_t(len(s.data(id)))
}

//export vm_auth_copy
func vm_auth_copy(p, id C.uint64_t, out *C.char, n C.size_t) C.uint64_t {
	defer bindingBarrier()
	s := loadScope(p)
	defer s.mu.Unlock()
	data := s.data(id)
	if out == nil || n < C.size_t(len(data)) {
		return 0
	}
	return C.uint64_t(copy(unsafe.Slice((*byte)(unsafe.Pointer(out)), len(data)), data))
}

//export vm_auth_srp
func vm_auth_srp(p, version, user, pass, salt, modulus, ephemeral C.uint64_t) C.uint64_t {
	defer bindingBarrier()
	s := loadScope(p)
	defer s.mu.Unlock()
	if version != 3 && version != 4 {
		return 0
	}
	return s.put(srp.NewAuth(int(version), s.str(user), s.data(pass), s.str(salt), s.str(modulus), s.str(ephemeral)))
}

// Only one complete signature packet may supply the notation list.
func bindingNotations(sig *pgp.PGPSignature) ([]byte, error) {
	reader := bytes.NewReader(sig.GetBinary())
	item, err := packet.Read(reader)
	signed, ok := item.(*packet.Signature)
	if err != nil || !ok || reader.Len() != 0 {
		return nil, io.ErrUnexpectedEOF
	}
	type notation struct {
		Name     string
		Value    []byte
		Critical bool
	}
	entries := make([]notation, 0, len(signed.Notations))
	for _, note := range signed.Notations {
		entries = append(entries, notation{note.Name, note.Value, note.IsCritical})
	}
	return json.Marshal(entries)
}

//export vm_auth_method
func vm_auth_method(p C.uint64_t, op *C.char, n C.size_t, a, b, c, d C.uint64_t) C.uint64_t {
	defer bindingBarrier()
	if n == 0 || n > 64 || op == nil {
		return 0
	}
	s := loadScope(p)
	defer s.mu.Unlock()
	switch C.GoStringN(op, C.int(n)) {
	case "mailbox":
		return s.put(srp.MailboxPassword(s.data(a), s.data(b)))
	case "proofs":
		if b != 2048 {
			return 0
		}
		return s.put(s.get(a).(*srp.Auth).GenerateProofs(int(b)))
	case "client_proof":
		return s.put(s.get(a).(*srp.Proofs).ClientProof, nil)
	case "client_ephemeral":
		return s.put(s.get(a).(*srp.Proofs).ClientEphemeral, nil)
	case "server_proof":
		return s.put(s.get(a).(*srp.Proofs).ExpectedServerProof, nil)

	case "key":
		return s.put(pgp.NewKeyFromArmored(s.str(a)))
	case "public":
		return bindingBool(!s.key(a).IsPrivate())
	case "active":
		return bindingBool(!s.key(a).IsRevoked() && !s.key(a).IsExpired())
	case "can_encrypt":
		return bindingBool(s.key(a).CanEncrypt())
	case "ring":
		return s.put(pgp.NewKeyRing(s.key(a)))
	case "unlock":
		return s.put(s.key(a).Unlock(s.data(b)))
	case "generate":
		return s.put(pgp.GenerateKey(s.str(a), s.str(b), "x25519", 0))
	case "lock":
		return s.put(s.key(a).Lock(s.data(b)))
	case "armor_key":
		return s.text(s.key(a).Armor())
	case "random":
		raw := make([]byte, 32)
		_, err := rand.Read(raw)
		return s.put(raw, err)
	case "base64":
		data := s.data(a)
		size := base64.StdEncoding.EncodedLen(len(data))
		if size > maxValueBytes {
			return 0
		}
		raw := make([]byte, size)
		base64.StdEncoding.Encode(raw, data)
		return s.put(raw, nil)
	case "concat":
		first, second := s.data(a), s.data(b)
		if len(first) > maxValueBytes-len(second) {
			return 0
		}
		raw := make([]byte, len(first)+len(second))
		copy(raw, first)
		copy(raw[len(first):], second)
		return s.put(raw, nil)

	case "message":
		return s.put(pgp.NewPGPMessageFromArmored(s.str(a)))
	case "armor":
		return s.text(s.get(a).(*pgp.PGPMessage).GetArmored())
	case "split":
		return s.put(s.get(a).(*pgp.PGPMessage).SplitMessage())
	case "key_packet":
		return s.put(s.get(a).(*pgp.PGPSplitMessage).GetBinaryKeyPacket(), nil)
	case "data_packet":
		return s.put(s.get(a).(*pgp.PGPSplitMessage).GetBinaryDataPacket(), nil)
	case "join":
		return s.put(pgp.NewPGPSplitMessage(s.data(a), s.data(b)).GetPGPMessage(), nil)
	case "plain":
		return s.put(pgp.NewPlainMessage(s.data(a)), nil)
	case "plain_text":
		return s.put(pgp.NewPlainMessageFromString(s.str(a)), nil)
	case "binary":
		return s.put(s.plain(a).GetBinary(), nil)
	case "utf8":
		return bindingBool(utf8.Valid(s.data(a)))
	case "encrypt":
		return s.put(s.ring(a).Encrypt(s.plain(b), s.optionalRing(c)))
	case "decrypt":
		return s.put(s.ring(a).Decrypt(s.get(b).(*pgp.PGPMessage), s.optionalRing(c), pgp.GetUnixTime()))
	case "signature":
		return s.put(pgp.NewPGPSignatureFromArmored(s.str(a)))
	case "armor_sig":
		return s.text(s.sig(a).GetArmored())
	case "sig_bytes":
		return s.put(s.sig(a).GetBinary(), nil)
	case "sign":
		return s.put(s.ring(a).SignDetached(s.plain(b)))
	case "verify":
		return bindingBool(s.ring(a).VerifyDetached(s.plain(b), s.sig(c), pgp.GetUnixTime()) == nil)
	case "sign_context":
		return s.put(s.ring(a).SignDetachedWithContext(s.plain(b), pgp.NewSigningContext(s.str(c), true)))
	case "verify_context":
		return bindingBool(s.ring(a).VerifyDetachedWithContext(s.plain(b), s.sig(c), pgp.GetUnixTime(), pgp.NewVerificationContext(s.str(d), true, 0)) == nil)
	case "notations":
		return s.put(bindingNotations(s.sig(a)))
	case "session":
		return s.put(pgp.GenerateSessionKeyAlgo("aes256"))
	case "session_from":
		if len(s.data(a)) != 32 {
			return 0
		}
		return s.put(pgp.NewSessionKeyFromToken(s.data(a), "aes256"), nil)
	case "session_bytes":
		return s.put(s.session(a).Key, nil)
	case "wrap":
		return s.put(s.ring(a).EncryptSessionKey(s.session(b)))
	case "unwrap":
		return s.put(s.ring(a).DecryptSessionKey(s.data(b)))
	case "seal":
		return s.put(s.session(a).Encrypt(s.plain(b)))
	case "seal_signed":
		return s.put(s.session(a).EncryptAndSign(s.plain(b), s.ring(c)))
	case "open":
		return s.put(s.session(a).Decrypt(s.data(b)))
	case "open_stream":
		if c == 0 || c > maxValueBytes {
			return 0
		}
		stream, err := s.session(a).DecryptStream(bytes.NewReader(s.data(b)), nil, pgp.GetUnixTime())
		if err != nil {
			return 0
		}
		// Authentication finishes at EOF. A limit of c+1 distinguishes a
		// valid body of exactly c bytes from an oversized or truncated one.
		data, err := io.ReadAll(io.LimitReader(stream, int64(c)+1))
		if err != nil || len(data) > int(c) {
			clear(data)
			return 0
		}
		return s.put(data, nil)
	}
	return 0
}
