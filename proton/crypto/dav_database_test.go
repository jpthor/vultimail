package main

import (
	"bufio"
	"bytes"
	"io"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"vultimail.local/proton/crypto/internal/interop"
)

// Exercise both directions through independent engines. Only the test process
// invokes the SQLite CLI. All databases are synthetic, below t.TempDir().
func TestDAVSQLiteCompatibility(t *testing.T) {
	for _, mode := range []string{"delete", "wal"} {
		t.Run(mode, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), "dav-invitations.sqlite")
			sql := func(statement string) string {
				t.Helper()
				out, err := exec.Command("sqlite3", "-batch", "-bail", "-init", os.DevNull, path, statement).CombinedOutput()
				if err != nil {
					t.Fatalf("sqlite3: %v: %s", err, out)
				}
				return strings.TrimSpace(string(out))
			}
			sql("PRAGMA journal_mode=" + mode + `;
 CREATE TABLE issuer(id INTEGER PRIMARY KEY, secret BLOB NOT NULL);
 INSERT INTO issuer VALUES(1, x'00ff0102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e');
 CREATE TABLE invites(owner TEXT,sender TEXT,origin TEXT,address TEXT COLLATE NOCASE,issued INTEGER,sent_id TEXT,proof TEXT,PRIMARY KEY(owner,sender,origin,address));
 INSERT INTO invites VALUES('o','s','https://example.org','Test@example.org',123,NULL,NULL);`)
			if err := os.Chmod(path, 0600); err != nil {
				t.Fatal(err)
			}
			open := func() *interop.Store {
				t.Helper()
				d := interop.Open(path)
				if d == nil {
					t.Fatal("open existing file")
				}
				return d
			}
			func() {
				d := open()
				defer d.Close()
				if !d.Exec("BEGIN IMMEDIATE") {
					t.Fatal("begin")
				}
				key := d.Key()
				if key == nil || !bytes.Equal(key.Seed()[:3], []byte{0, 255, 1}) {
					t.Fatal("issuer changed")
				}
				row, ok := d.Run("SELECT issued,sent_id,proof,address FROM invites WHERE owner=? AND sender=? AND origin=? AND address=?", "o", "s", "https://example.org", "test@example.org")
				if !ok || strings.Join(row, "|") != "123|||Test@example.org" {
					t.Fatal("lookup")
				}
				if !d.Exec("UPDATE invites SET sent_id=? WHERE address=?", "message'1", "TEST@example.org") || !d.Exec("COMMIT") {
					t.Fatal("commit")
				}
			}()
			func() {
				d := open()
				defer d.Close()
				if !d.Exec("BEGIN IMMEDIATE") || !d.Exec("DELETE FROM invites") {
					t.Fatal("rollback fixture")
				}
			}()
			if got := sql("PRAGMA integrity_check; SELECT sent_id,typeof(secret),length(secret) FROM invites,issuer;"); got != "ok\nmessage'1|blob|32" {
				t.Fatal(got)
			}
			path = filepath.Join(filepath.Dir(path), ".members.sqlite")
			sql("PRAGMA journal_mode=" + mode + `; CREATE TABLE members(label TEXT PRIMARY KEY,address TEXT UNIQUE COLLATE NOCASE,origin TEXT);
 INSERT INTO members VALUES('first','User@example.org','https://example.org');`)
			if err := os.Chmod(path, 0600); err != nil {
				t.Fatal(err)
			}
			func() {
				d := open()
				defer d.Close()
				if !d.Exec("BEGIN IMMEDIATE") || !d.Exec("INSERT INTO members VALUES(?,?,?)", "second", "next@example.org", "https://example.org") || !d.Exec("COMMIT") {
					t.Fatal("members commit")
				}
				if d.Exec("INSERT INTO members VALUES(?,?,?)", "other", "USER@example.org", "https://example.org") {
					t.Fatal("NOCASE collision")
				}
			}()
			if got := sql("PRAGMA integrity_check; SELECT label FROM members ORDER BY label;"); got != "ok\nfirst\nsecond" {
				t.Fatal(got)
			}
		})
	}
}

// This historical database predates native JSON ledgers. Verify the file is
// readable without importing unbound legacy names into any owner's ledger.
func TestDAVLegacyNames(t *testing.T) {
	path := filepath.Join(t.TempDir(), "names.sqlite")
	uid := strings.Repeat("a", 64)
	sql := func(statement string) string {
		t.Helper()
		out, err := exec.Command("sqlite3", "-batch", "-bail", "-init", os.DevNull, path, statement).CombinedOutput()
		if err != nil {
			t.Fatalf("%v: %s", err, out)
		}
		return strings.TrimSpace(string(out))
	}
	sql("CREATE TABLE names (collection TEXT, uid TEXT, href TEXT, PRIMARY KEY(collection,uid), UNIQUE(collection,href)); INSERT INTO names VALUES('vulti/contacts','" + uid + "','phone.vcf');")
	if err := os.Chmod(path, 0600); err != nil {
		t.Fatal(err)
	}
	func() {
		d := interop.Open(path)
		if d == nil {
			t.Fatal("open names")
		}
		defer d.Close()
		row, ok := d.Run("SELECT href FROM names WHERE collection=? AND uid=?", "vulti/contacts", uid)
		if !ok || len(row) != 1 || row[0] != "phone.vcf" {
			t.Fatal("legacy href")
		}
	}()
	if sql("PRAGMA integrity_check;SELECT href FROM names;") != "ok\nphone.vcf" {
		t.Fatal("changed legacy names")
	}
}

func TestDAVConcurrentWriter(t *testing.T) {
	for _, mode := range []string{"wal", "delete"} {
		t.Run(mode, func(t *testing.T) {
			path := filepath.Join(t.TempDir(), ".members.sqlite")
			if err := os.WriteFile(path, nil, 0600); err != nil {
				t.Fatal(err)
			}
			cmd := exec.Command("sqlite3", "-batch", "-bail", "-init", os.DevNull, path)
			input, err := cmd.StdinPipe()
			if err != nil {
				t.Fatal(err)
			}
			output, err := cmd.StdoutPipe()
			if err != nil {
				t.Fatal(err)
			}
			if err = cmd.Start(); err != nil {
				t.Fatal(err)
			}
			defer func() { input.Close(); cmd.Wait() }()
			if _, err = io.WriteString(input, "PRAGMA journal_mode="+mode+"; CREATE TABLE members(label TEXT PRIMARY KEY); BEGIN IMMEDIATE; INSERT INTO members VALUES('uncommitted');\n.print ready\n"); err != nil {
				t.Fatal(err)
			}
			reader := bufio.NewScanner(output)
			if !reader.Scan() || reader.Text() != mode || !reader.Scan() || reader.Text() != "ready" {
				t.Fatal("lock fixture")
			}
			if d := interop.Open(path); d != nil {
				defer d.Close()
				if d.Exec("BEGIN IMMEDIATE") {
					t.Fatal("concurrent writer admitted")
				}
			}
		})
	}
}

func TestIssuerSnapshot(t *testing.T) {
	for _, mode := range []string{"delete", "wal"} {
		t.Run(mode, func(t *testing.T) {
			dir := t.TempDir()
			path := filepath.Join(dir, "issuer.sqlite")
			first := interop.CurrentIssuer(path)
			if first == nil {
				t.Fatal("bootstrap")
			}
			defer interop.Clear(first)
			if got := interop.ReadIssuer(path); !bytes.Equal(got, first) {
				t.Fatal("snapshot mismatch")
			}
			// Simulate a rotation through an independent SQLite connection.
			run := func(sql string) {
				t.Helper()
				if out, err := exec.Command("sqlite3", "-batch", "-bail", "-init", os.DevNull, path, sql).CombinedOutput(); err != nil {
					t.Fatalf("%v %s", err, out)
				}
			}
			run("PRAGMA journal_mode=" + mode + ";UPDATE issuer SET secret=zeroblob(32)")
			rotated := interop.CurrentIssuer(path)
			if rotated == nil || !bytes.Equal(rotated.Seed(), make([]byte, 32)) {
				t.Fatal("stale key")
			}
			defer interop.Clear(rotated)
			if err := os.Chmod(path, 0644); err != nil {
				t.Fatal(err)
			}
			if interop.CurrentIssuer(path) != nil {
				t.Fatal("unsafe permissions")
			}
			if err := os.Chmod(path, 0600); err != nil {
				t.Fatal(err)
			}
			if err := os.Symlink(path, path+".link"); err != nil {
				t.Fatal(err)
			}
			if interop.CurrentIssuer(path+".link") != nil {
				t.Fatal("symlink accepted")
			}
			run("UPDATE issuer SET secret=zeroblob(31)")
			if interop.CurrentIssuer(path) != nil {
				t.Fatal("malformed seed accepted")
			}
		})
	}
}
