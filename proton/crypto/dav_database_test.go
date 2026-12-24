package main

import (
	"bytes"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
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
			open := func() *inviteStore {
				t.Helper()
				d := openInviteStore(path)
				if d == nil {
					t.Fatal("open existing file")
				}
				return d
			}
			func() {
				d := open()
				defer d.close()
				if !d.exec("BEGIN IMMEDIATE") {
					t.Fatal("begin")
				}
				key := d.key()
				if key == nil || !bytes.Equal(key.Seed()[:3], []byte{0, 255, 1}) {
					t.Fatal("issuer changed")
				}
				row, ok := d.run("SELECT issued,sent_id,proof,address FROM invites WHERE owner=? AND sender=? AND origin=? AND address=?", "o", "s", "https://example.org", "test@example.org")
				if !ok || strings.Join(row, "|") != "123|||Test@example.org" {
					t.Fatal("lookup")
				}
				if !d.exec("UPDATE invites SET sent_id=? WHERE address=?", "message'1", "TEST@example.org") || !d.exec("COMMIT") {
					t.Fatal("commit")
				}
			}()
			func() {
				d := open()
				defer d.close()
				if !d.exec("BEGIN IMMEDIATE") || !d.exec("DELETE FROM invites") {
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
				defer d.close()
				if !d.exec("BEGIN IMMEDIATE") || !d.exec("INSERT INTO members VALUES(?,?,?)", "second", "next@example.org", "https://example.org") || !d.exec("COMMIT") {
					t.Fatal("members commit")
				}
				if d.exec("INSERT INTO members VALUES(?,?,?)", "other", "USER@example.org", "https://example.org") {
					t.Fatal("NOCASE collision")
				}
			}()
			if got := sql("PRAGMA integrity_check; SELECT label FROM members ORDER BY label;"); got != "ok\nfirst\nsecond" {
				t.Fatal(got)
			}
		})
	}
}
