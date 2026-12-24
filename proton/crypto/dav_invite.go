package main

/*
#cgo LDFLAGS: -lsqlite3
#include <stdlib.h>
#include <sqlite3.h>
static int bindInvite(sqlite3_stmt *s, int i, const char *text) {
    return sqlite3_bind_text(s,i,text,-1,SQLITE_TRANSIENT);
}
static char *inviteText(sqlite3_stmt *s,int i) {return (char *)sqlite3_column_text(s,i);}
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

type inviteStore struct{ db *C.sqlite3 }

// SQL is fixed. Bind each scope component independently even for an existing
// Python-era issuer. Only single-row lookups are used.
func (d inviteStore) run(query string, args ...string) ([]string, bool) {
	var stmt *C.sqlite3_stmt
	sql := C.CString(query)
	defer C.free(unsafe.Pointer(sql))
	if C.sqlite3_prepare_v2(d.db, sql, -1, &stmt, nil) != C.SQLITE_OK {
		return nil, false
	}
	defer C.sqlite3_finalize(stmt)
	if int(C.sqlite3_bind_parameter_count(stmt)) != len(args) {
		return nil, false
	}
	for i, v := range args {
		if strings.ContainsRune(v, 0) {
			return nil, false
		}
		value := C.CString(v)
		rc := C.bindInvite(stmt, C.int(i+1), value)
		C.free(unsafe.Pointer(value))
		if rc != C.SQLITE_OK {
			return nil, false
		}
	}
	switch C.sqlite3_step(stmt) {
	case C.SQLITE_DONE:
		return nil, true
	case C.SQLITE_ROW:
		values := make([]string, int(C.sqlite3_column_count(stmt)))
		for i := range values {
			p := C.inviteText(stmt, C.int(i))
			n := C.sqlite3_column_bytes(stmt, C.int(i))
			if n > 8192 {
				return nil, false
			}
			if p != nil {
				values[i] = C.GoStringN(p, n)
			}
		}
		return values, C.sqlite3_step(stmt) == C.SQLITE_DONE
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

func openInviteStore(path string) *inviteStore {
	f, err := os.OpenFile(path, os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0600)
	if err != nil {
		return nil
	}
	info, err := f.Stat()
	f.Close()
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm() != 0600 {
		return nil
	}
	st := info.Sys().(*syscall.Stat_t)
	if int(st.Uid) != os.Geteuid() || st.Nlink != 1 {
		return nil
	}
	file := C.CString(path)
	defer C.free(unsafe.Pointer(file))
	d := inviteStore{}
	rc := C.sqlite3_open_v2(file, &d.db, C.SQLITE_OPEN_READWRITE, nil)
	if rc != C.SQLITE_OK {
		d.close()
		return nil
	}
	return &d
}
func (d inviteStore) close() {
	if d.db != nil {
		C.sqlite3_close(d.db)
	}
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
	d := openInviteStore(path)
	if d == nil {
		return nil
	}
	defer C.sqlite3_close(d.db)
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
	if req.Action == "settings" {
		result["public_key"] = hex.EncodeToString(key.Public().(ed25519.PublicKey))
		if !d.exec("COMMIT") {
			return nil
		}
		data, _ := json.Marshal(result)
		return data
	}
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
