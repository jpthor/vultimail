// Package interop exposes the native database ABI only to the independent SQLite tests.
package interop

/*
#cgo LDFLAGS: -L${SRCDIR}/../../../build -lvmdb -lm
#include "../../../build/vmdb.h"
*/
import "C"
import (
	"crypto/ed25519"
	"crypto/rand"
	"fmt"
	"os"
	"runtime"
	"strconv"
	"strings"
	"syscall"
	"unsafe"
)

type Store struct{ db C.uint64_t }

// Only fixed single-row statements. The generated Blood header defines both
// status codes and value types. Never convert the binary signing seed to text.
func (d Store) Run(query string, args ...string) (row []string, ok bool) {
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
func (d Store) Exec(sql string, args ...string) bool { _, ok := d.Run(sql, args...); return ok }
func (d Store) Key() ed25519.PrivateKey {
	if !d.Exec("CREATE TABLE IF NOT EXISTS issuer (id INTEGER PRIMARY KEY, secret BLOB NOT NULL)") ||
		!d.Exec("CREATE TABLE IF NOT EXISTS invites (owner TEXT, sender TEXT, origin TEXT, address TEXT COLLATE NOCASE, issued INTEGER, sent_id TEXT, proof TEXT, PRIMARY KEY(owner, sender, origin, address))") {
		return nil
	}
	row, ok := d.Run("SELECT secret FROM issuer WHERE id=1")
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
	if err != nil || !d.Exec(fmt.Sprintf("INSERT INTO issuer VALUES(1,x'%x')", key.Seed())) {
		return nil
	}
	return key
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
func Open(path string) *Store {
	if !privateInviteFile(path) {
		return nil
	}
	// Blood's embedding API requires entry and exit on the same OS thread.
	runtime.LockOSThread()
	if C.vmdb_thread_enter() != 0 {
		runtime.UnlockOSThread()
		return nil
	}
	d := new(Store)
	name := []byte(path)
	if C.bsqlite_open((*C.uint8_t)(unsafe.Pointer(&name[0])), C.size_t(len(name)), C.BSQLITE_OPEN_WRITER, &d.db) != C.BSQLITE_OK {
		d.Close()
		return nil
	}
	return d
}
func (d Store) Close() {
	if d.db != 0 {
		C.bsqlite_close(d.db)
	}
	C.vmdb_thread_leave()
	runtime.UnlockOSThread()
}
func Clear(key ed25519.PrivateKey) { clear(key) }

// Load the existing issuer through one read-only Blood snapshot. An absent
// issuer still needs the serialized bootstrap path, including a second
// lookup under BEGIN IMMEDIATE in case another process just initialized it.
func CurrentIssuer(path string) ed25519.PrivateKey {
	if !privateInviteFile(path) {
		return nil
	}
	if key := ReadIssuer(path); key != nil {
		return key
	}
	d := Open(path)
	if d == nil {
		return nil
	}
	defer d.Close()
	if !d.Exec("BEGIN IMMEDIATE") {
		return nil
	}
	key := d.Key()
	if key == nil {
		return nil
	}
	if !d.Exec("COMMIT") {
		Clear(key)
		return nil
	}
	return key
}

func ReadIssuer(path string) ed25519.PrivateKey {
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
