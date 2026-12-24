package main

/*
#cgo LDFLAGS: -L${SRCDIR}/../build -lvmdb -lm
#include "../build/vmdb.h"
*/
import "C"
import (
	"crypto/ed25519"
	"crypto/rand"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"net/url"
	"os"
	"path/filepath"
	"regexp"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"time"
	"unsafe"
)

var inviteOrigin = regexp.MustCompile(`^https://[A-Za-z0-9.-]+(:[0-9]{1,5})?$`)
var inviteLabel = regexp.MustCompile(`^[a-z][a-z0-9_-]{0,47}$`)

func validInviteOrigin(origin string) bool {
	u, err := url.Parse(origin)
	if err != nil || !inviteOrigin.MatchString(origin) || u.Hostname() == "" || len(origin) > 270 {
		return false
	}
	if u.Port() == "" {
		return true
	}
	n, err := strconv.Atoi(u.Port())
	return err == nil && n > 0 && n <= 65535
}

type inviteStore struct{ db C.uint64_t }

// Only fixed single-row statements. The generated Blood header defines both
// status codes and value types. Never convert the binary signing seed to text.
func (d inviteStore) run(query string, args ...string) (row []string, ok bool) {
	var stmt C.uint64_t
	sql := []byte(query)
	if len(sql) == 0 || C.bsqlite_prepare(d.db, (*C.uint8_t)(unsafe.Pointer(&sql[0])), C.size_t(len(sql)), &stmt) != C.BSQLITE_OK {
		return nil, false
	}
	defer func() {
		if C.bsqlite_finalize(stmt) != C.BSQLITE_OK {
			row, ok = nil, false
		}
	}()
	var count C.uint32_t
	if C.bsqlite_bind_parameter_count(stmt, &count) != C.BSQLITE_OK || int(count) != len(args) {
		return nil, false
	}
	for i, v := range args {
		if strings.ContainsRune(v, 0) {
			return nil, false
		}
		value := []byte(v)
		var p *C.uint8_t
		if len(value) > 0 {
			p = (*C.uint8_t)(unsafe.Pointer(&value[0]))
		}
		if C.bsqlite_bind_text(stmt, C.uint32_t(i+1), p, C.size_t(len(value))) != C.BSQLITE_OK {
			return nil, false
		}
	}
	switch C.bsqlite_step(stmt) {
	case C.BSQLITE_DONE:
		return nil, true
	case C.BSQLITE_ROW:
		if C.bsqlite_column_count(stmt, &count) != C.BSQLITE_OK || count == 0 || count > 4 {
			return nil, false
		}
		values := make([]string, count)
		for i := range values {
			col := C.uint32_t(i)
			var kind C.uint32_t
			if C.bsqlite_column_type(stmt, col, &kind) != C.BSQLITE_OK {
				return nil, false
			}
			switch kind {
			case C.BSQLITE_NULL:
				continue
			case C.BSQLITE_INTEGER:
				var n C.int64_t
				if C.bsqlite_column_int64(stmt, col, &n) != C.BSQLITE_OK {
					return nil, false
				}
				values[i] = strconv.FormatInt(int64(n), 10)
			case C.BSQLITE_BLOB, C.BSQLITE_TEXT:
				var buf [8192]byte
				var size C.uint64_t
				var rc C.int32_t
				if kind == C.BSQLITE_BLOB {
					rc = C.bsqlite_column_blob(stmt, col, (*C.uint8_t)(unsafe.Pointer(&buf[0])), C.size_t(len(buf)), &size)
				} else {
					rc = C.bsqlite_column_text(stmt, col, (*C.uint8_t)(unsafe.Pointer(&buf[0])), C.size_t(len(buf)), &size)
				}
				if rc != C.BSQLITE_OK || size > 8192 {
					return nil, false
				}
				values[i] = string(buf[:size])
				clear(buf[:])
			default:
				return nil, false
			}
		}
		return values, C.bsqlite_step(stmt) == C.BSQLITE_DONE
	}
	return nil, false
}
func (d inviteStore) exec(sql string, args ...string) bool { _, ok := d.run(sql, args...); return ok }
func (d inviteStore) key() ed25519.PrivateKey {
	if !d.exec("CREATE TABLE IF NOT EXISTS issuer (id INTEGER PRIMARY KEY, secret BLOB NOT NULL)") ||
		!d.exec("CREATE TABLE IF NOT EXISTS invites (owner TEXT, sender TEXT, origin TEXT, address TEXT COLLATE NOCASE, issued INTEGER, sent_id TEXT, proof TEXT, PRIMARY KEY(owner, sender, origin, address))") {
		return nil
	}
	row, ok := d.run("SELECT secret FROM issuer WHERE id=1")
	if !ok {
		return nil
	}
	if row != nil {
		if len(row[0]) != ed25519.SeedSize {
			return nil
		}
		return ed25519.NewKeyFromSeed([]byte(row[0]))
	}
	_, key, err := ed25519.GenerateKey(rand.Reader)
	if err != nil || !d.exec(fmt.Sprintf("INSERT INTO issuer VALUES(1,x'%x')", key.Seed())) {
		return nil
	}
	return key
}

type inviteRequest struct {
	Action, Owner, Sender, Origin, Address, Sent string
	Issued                                       int64
}

func privateInviteFile(path string) bool {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0600)
	if err != nil {
		return false
	}
	info, err := f.Stat()
	f.Close()
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm() != 0600 {
		return false
	}
	st := info.Sys().(*syscall.Stat_t)
	if int(st.Uid) != os.Geteuid() || st.Nlink != 1 {
		return false
	}
	return true
}
func openInviteStore(path string) *inviteStore {
	if !privateInviteFile(path) {
		return nil
	}
	// Blood's embedding API requires entry and exit on the same OS thread.
	runtime.LockOSThread()
	if C.vmdb_thread_enter() != 0 {
		runtime.UnlockOSThread()
		return nil
	}
	d := new(inviteStore)
	name := []byte(path)
	if C.bsqlite_open((*C.uint8_t)(unsafe.Pointer(&name[0])), C.size_t(len(name)), C.BSQLITE_OPEN_WRITER, &d.db) != C.BSQLITE_OK {
		d.close()
		return nil
	}
	return d
}
func (d inviteStore) close() {
	if d.db != 0 {
		C.bsqlite_close(d.db)
	}
	C.vmdb_thread_leave()
	runtime.UnlockOSThread()
}
func davInvite(r *Request) []byte {
	if r.Data == "family" && root == "" && lock == nil {
		return familyVault(r.Session)
	}
	var req inviteRequest
	if root == "" || lock == nil || json.Unmarshal(r.Session, &req) != nil || req.Owner == "" || req.Sender == "" {
		return nil
	}
	config := filepath.Join(root, "dav-invitations.json")
	if _, err := os.Lstat(config); os.IsNotExist(err) {
		return []byte(`{"enabled":false}`)
	}
	var cfg struct{ Sender, Origin string }
	if json.Unmarshal(readPrivate(config), &cfg) != nil || cfg.Sender != req.Sender || !validInviteOrigin(cfg.Origin) {
		return nil
	}
	if req.Action != "settings" && req.Origin != cfg.Origin {
		return nil
	}
	path := filepath.Join(root, "dav-invitations.sqlite")
	if req.Action == "settings" {
		key := currentIssuer(path)
		if key == nil {
			return nil
		}
		defer keyClearInvite(key)
		data, _ := json.Marshal(map[string]any{"enabled": true, "origin": cfg.Origin, "now": time.Now().Unix(), "public_key": hex.EncodeToString(key.Public().(ed25519.PublicKey))})
		return data
	}
	d := openInviteStore(path)
	if d == nil {
		return nil
	}
	defer d.close()
	if !d.exec("BEGIN IMMEDIATE") {
		return nil
	}
	key := d.key()
	if key == nil {
		return nil
	}
	defer keyClearInvite(key)
	now := time.Now().Unix()
	result := map[string]any{"enabled": true, "origin": cfg.Origin, "now": now}
	if req.Address == "" {
		return nil
	}
	const where = " WHERE owner=? AND sender=? AND origin=? AND address=?"
	scope := []string{req.Owner, req.Sender, req.Origin, req.Address}
	row, ok := d.run("SELECT issued,sent_id,proof,address FROM invites"+where, scope...)
	if !ok {
		return nil
	}
	var err error
	var issued int64
	if row != nil {
		issued, err = strconv.ParseInt(row[0], 10, 64)
		if err != nil || issued < 1 || issued > now {
			return nil
		}
		result["issued"] = issued
		result["sent_id"] = row[1]
		result["address"] = row[3]
	}
	const ttl = 86400
	switch req.Action {
	case "reserve":
		if issued <= now-ttl {
			if !d.exec("DELETE FROM invites WHERE issued<=?", strconv.FormatInt(now-ttl, 10)) ||
				!d.exec("INSERT INTO invites(owner,sender,origin,address,issued) VALUES(?,?,?,?,?)", append(scope, strconv.FormatInt(now, 10))...) {
				return nil
			}
			result["reserved"] = true
			result["issued"] = now
		}
	case "sent":
		if row == nil || issued != req.Issued || req.Sent == "" || row[1] != "" || !d.exec("UPDATE invites SET sent_id=?"+where, append([]string{req.Sent}, scope...)...) {
			return nil
		}
		result["saved"] = true
	case "lookup":
	case "deliver":
		if row == nil || issued != req.Issued || issued <= now-ttl || req.Sent == "" || req.Sent != row[1] {
			return nil
		}
		payload, err := json.Marshal([]any{"vultidav-join-v1", req.Origin, req.Sender, row[3], issued})
		if err != nil {
			return nil
		}
		proof := fmt.Sprintf("%x.%x", payload, ed25519.Sign(key, payload))
		if row[2] != "" && row[2] != proof {
			return nil
		}
		if row[2] == "" && !d.exec("UPDATE invites SET proof=?"+where, append([]string{proof}, scope...)...) {
			return nil
		}
		if !d.exec("COMMIT") {
			return nil
		}
		label := postInvite(req.Origin, proof)
		if !inviteLabel.MatchString(label) {
			return nil
		}
		return []byte(`{"verified":true,"account":"` + label + `"}`)
	default:
		return nil
	}
	if !d.exec("COMMIT") {
		return nil
	}
	data, _ := json.Marshal(result)
	return data
}

func keyClearInvite(key ed25519.PrivateKey) { clear(key) }

// Load the existing issuer through one read-only Blood snapshot. An absent
// issuer still needs the serialized bootstrap path, including a second
// lookup under BEGIN IMMEDIATE in case another process just initialized it.
func currentIssuer(path string) ed25519.PrivateKey {
	if !privateInviteFile(path) {
		return nil
	}
	if key := readIssuer(path); key != nil {
		return key
	}
	d := openInviteStore(path)
	if d == nil {
		return nil
	}
	defer d.close()
	if !d.exec("BEGIN IMMEDIATE") {
		return nil
	}
	key := d.key()
	if key == nil {
		return nil
	}
	if !d.exec("COMMIT") {
		keyClearInvite(key)
		return nil
	}
	return key
}

func readIssuer(path string) ed25519.PrivateKey {
	runtime.LockOSThread()
	defer runtime.UnlockOSThread()
	if C.vmdb_thread_enter() != 0 {
		return nil
	}
	defer C.vmdb_thread_leave()
	var seed [ed25519.SeedSize]byte
	defer clear(seed[:])
	name := []byte(path)
	if !bool(C.bsqlite_read_seed((*C.uint8_t)(unsafe.Pointer(&name[0])), C.size_t(len(name)), (*C.uint8_t)(unsafe.Pointer(&seed[0])), C.size_t(len(seed)))) {
		return nil
	}
	return ed25519.NewKeyFromSeed(seed[:])
}
