package main

import (
	"encoding/json"
	"io"
	"os"
	"path/filepath"
	"regexp"
	"syscall"
)

// The caller selects a private directory, never a session filename.
var root string
var sessionPath string
var lock *os.File

func readPrivate(path string) []byte {
	f, err := os.OpenFile(path, os.O_RDONLY|syscall.O_NOFOLLOW|syscall.O_NONBLOCK, 0)
	if err != nil {
		return nil
	}
	defer f.Close()
	info, err := f.Stat()
	if err != nil || !info.Mode().IsRegular() || info.Mode().Perm()&0077 != 0 || int(info.Sys().(*syscall.Stat_t).Uid) != os.Geteuid() {
		return nil
	}
	data, err := io.ReadAll(io.LimitReader(f, 1<<20))
	if err != nil || len(data) >= 1<<20 {
		return nil
	}
	return data
}

func vault(r *Request) []byte {
	if r.Op == "config" {
		if lock != nil || os.Geteuid() == 0 {
			return nil
		}
		root = os.Getenv("VULTIMAIL_AUTH_DIR")
		if !filepath.IsAbs(root) || filepath.Clean(root) != root {
			return nil
		}
		info, err := os.Lstat(root)
		if err != nil || !info.IsDir() || info.Mode().Perm() != 0700 || int(info.Sys().(*syscall.Stat_t).Uid) != os.Geteuid() {
			return nil
		}
		f, err := os.OpenFile(filepath.Join(root, "protonlite.lock"), os.O_CREATE|os.O_RDWR|syscall.O_NOFOLLOW, 0600)
		if err != nil {
			return nil
		}
		if syscall.Flock(int(f.Fd()), syscall.LOCK_EX|syscall.LOCK_NB) != nil {
			f.Close()
			return nil
		}
		lock = f
		data := readPrivate(filepath.Join(root, "policy.json"))
		var policy struct{ Fingerprint string }
		if json.Unmarshal(data, &policy) != nil || !regexp.MustCompile("^(?:[A-Fa-f0-9]{40}|[A-Fa-f0-9]{64})$").MatchString(policy.Fingerprint) {
			return nil
		}
		sessionPath = filepath.Join(root, "protonlite-session."+policy.Fingerprint+".gpg")
		return data
	}
	if sessionPath == "" {
		return nil
	}
	if r.Op == "load" {
		encrypted := readPrivate(sessionPath)
		if len(encrypted) == 0 {
			return nil
		}
		return protect(encrypted, false)
	}
	if r.Op != "persist" && r.Op != "enroll" || len(r.Session) == 0 {
		return nil
	}
	sealed := protect(r.Session, true)
	if len(sealed) == 0 || len(sealed) >= 1<<20 {
		return nil
	}
	f, err := os.CreateTemp(root, ".session-")
	if err != nil {
		return nil
	}
	defer os.Remove(f.Name())
	_, err = f.Write(sealed)
	if err != nil || f.Sync() != nil {
		f.Close()
		return nil
	}
	if f.Close() != nil {
		return nil
	}
	if r.Op == "enroll" {
		if os.Link(f.Name(), sessionPath) != nil {
			return nil
		}
	} else if os.Rename(f.Name(), sessionPath) != nil {
		return nil
	}
	dir, err := os.Open(root)
	if err != nil {
		return nil
	}
	defer dir.Close()
	if dir.Sync() != nil {
		return nil
	}
	return []byte("ok")
}
