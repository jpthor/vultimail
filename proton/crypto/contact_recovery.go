package main

import (
	"bytes"
	"crypto/rand"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
	"golang.org/x/sys/unix"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"sort"
	"syscall"
	"time"
	"unicode/utf16"
)

var recoveryName = regexp.MustCompile("^[0-9]{10}-[a-f0-9]{32}$")

// The owner supplies only the account identity and authenticated key material.
// Neither the directory name nor a path component comes from the MCP client.
func recoveryDirectory(account string) (string, error) {
	base := os.Getenv("VULTIMAIL_AUTH_DIR")
	if !filepath.IsAbs(base) || account == "" || len(account) > 512 || os.Geteuid() == 0 {
		return "", os.ErrPermission
	}
	for _, part := range []string{"", "contact-recovery", fmt.Sprintf("%x", sha256.Sum256(legacyJSON(account)))} {
		if part != "" {
			base = filepath.Join(base, part)
			if err := os.Mkdir(base, 0700); err != nil && !os.IsExist(err) {
				return "", err
			}
		}
		info, err := os.Lstat(base)
		if err != nil || !info.IsDir() || info.Mode().Perm() != 0700 || int(info.Sys().(*syscall.Stat_t).Uid) != os.Geteuid() {
			return "", os.ErrPermission
		}
	}
	return base, nil
}

type recoveryEnvelope struct {
	Account string
	ID      string
	Records json.RawMessage
}

func loadRecovery(ring *pgp.KeyRing, dir, account, id string) []byte {
	if !recoveryName.MatchString(id) {
		return nil
	}
	f, err := os.OpenFile(filepath.Join(dir, id), os.O_RDONLY|unix.O_NOFOLLOW|unix.O_NONBLOCK, 0)
	if err != nil {
		return nil
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm() != 0600 || info.Size() > 18000000 || info.Size() <= 0 {
		return nil
	}
	st := info.Sys().(*syscall.Stat_t)
	if int(st.Uid) != os.Geteuid() || st.Nlink != 1 {
		return nil
	}
	data, err := io.ReadAll(io.LimitReader(f, 18000001))
	if err != nil || int64(len(data)) != info.Size() {
		return nil
	}
	if len(data) > 0 && data[0] == 91 {
		return legacyRecovery(ring, data, account, id)
	}
	msg, err := pgp.NewPGPMessageFromArmored(string(data))
	if err != nil {
		return nil
	}
	plain, err := ring.Decrypt(msg, ring, pgp.GetUnixTime())
	if err != nil {
		return nil
	}
	defer clear(plain.GetBinary())
	var record recoveryEnvelope
	if json.Unmarshal(plain.GetBinary(), &record) != nil || record.ID != id || record.Account != account {
		return nil
	}
	return record.Records
}

func contactRecovery(r *Request) []byte {
	if r.Expected == "legacy-digest" {
		return legacyCards(r.Data)
	}
	dir, err := recoveryDirectory(r.Username)
	if err != nil {
		return nil
	}
	if r.Expected == "list" {
		files, err := os.ReadDir(dir)
		if err != nil {
			return nil
		}
		names := []string{}
		for _, entry := range files {
			if entry.Type().IsRegular() && recoveryName.MatchString(entry.Name()) {
				names = append(names, entry.Name())
			}
		}
		sort.Sort(sort.Reverse(sort.StringSlice(names)))
		if len(names) > 100 {
			names = names[:100]
		}
		out, _ := json.Marshal(map[string][]string{"snapshots": names})
		return out
	}
	ring := driveRing(driveKey{Key: r.PrivateKey, Pass: []byte(r.Passphrase)})
	if ring == nil {
		return nil
	}
	defer ring.ClearPrivateParams()
	if r.Expected == "load" {
		return loadRecovery(ring, dir, r.Username, r.Data)
	}
	if r.Expected != "save" || len(r.Data) > 6<<20 || len(r.Data) == 0 || r.Data[0] != '[' {
		return nil
	}
	var nonce [16]byte
	if _, err = rand.Read(nonce[:]); err != nil {
		return nil
	}
	id := fmt.Sprintf("%d-%x", time.Now().Unix(), nonce)
	if !recoveryName.MatchString(id) {
		return nil
	}
	envelope, err := json.Marshal(recoveryEnvelope{r.Username, id, json.RawMessage(r.Data)})
	if err != nil {
		return nil
	}
	defer clear(envelope)
	sealed := driveWrap(ring, envelope, ring)
	if sealed == "" {
		return nil
	}
	f, err := os.OpenFile(filepath.Join(dir, id), os.O_WRONLY|os.O_CREATE|os.O_EXCL|unix.O_NOFOLLOW, 0600)
	if err != nil {
		return nil
	}
	_, err = io.WriteString(f, sealed)
	if err == nil {
		err = f.Sync()
	}
	if f.Close() != nil || err != nil {
		return nil
	}
	folder, err := os.Open(dir)
	if err != nil {
		return nil
	}
	defer folder.Close()
	if folder.Sync() != nil {
		return nil
	}
	verified := loadRecovery(ring, dir, r.Username, id)
	defer clear(verified)
	expected := recoveryEnvelope{}
	if json.Unmarshal(envelope, &expected) != nil || !bytes.Equal(verified, expected.Records) {
		return nil
	}
	return []byte(id)
}

// Older owners stored signed, encrypted v1 arrays. Preserve the canonical JSON
// used by their directory and post-write hashes, including ASCII escapes.
func legacyJSON(value any) []byte {
	var buf bytes.Buffer
	enc := json.NewEncoder(&buf)
	enc.SetEscapeHTML(false)
	if enc.Encode(value) != nil {
		return nil
	}
	var out bytes.Buffer
	for _, c := range utf16.Encode([]rune(string(bytes.TrimSuffix(buf.Bytes(), []byte("\n"))))) {
		if c >= 127 {
			fmt.Fprintf(&out, "\\u%04x", c)
		} else {
			out.WriteByte(byte(c))
		}
	}
	return out.Bytes()
}

func legacyCards(data string) []byte {
	var cards []struct {
		Data, Signature string
		Type            int
	}
	if json.Unmarshal([]byte(data), &cards) != nil || len(cards) < 1 || len(cards) > 2 {
		return nil
	}
	for i, c := range cards {
		if c.Type != 2+i || c.Data == "" || c.Signature == "" {
			return nil
		}
	}
	return []byte(fmt.Sprintf("%x", sha256.Sum256(legacyJSON(cards))))
}

func legacyRecovery(ring *pgp.KeyRing, data []byte, account, id string) []byte {
	var pair []string
	if json.Unmarshal(data, &pair) != nil || len(pair) != 2 {
		return nil
	}
	msg, err := pgp.NewPGPMessageFromArmored(pair[0])
	if err != nil {
		return nil
	}
	sig, err := pgp.NewPGPSignatureFromArmored(pair[1])
	if err != nil {
		return nil
	}
	plain, err := ring.Decrypt(msg, nil, pgp.GetUnixTime())
	if err != nil {
		return nil
	}
	defer clear(plain.GetBinary())
	if ring.VerifyDetached(plain, sig, pgp.GetUnixTime()) != nil {
		return nil
	}
	var fields []json.RawMessage
	if json.Unmarshal(plain.GetBinary(), &fields) != nil || len(fields) != 4 {
		return nil
	}
	for i, expected := range []string{"contact-recovery-v1", account, id} {
		var text string
		if json.Unmarshal(fields[i], &text) != nil || text != expected {
			return nil
		}
	}
	return fields[3]
}
