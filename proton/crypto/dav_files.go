package main

import (
	"io"
	"os"
	"path/filepath"
	"syscall"
)

// The owner binds DAV only after Blood has acquired the exclusive lock and
// validated its policy. Family receivers do not have an owner directory.
var root string

func bindDAVOwner(path string) []byte {
	if root != "" || os.Geteuid() == 0 || !filepath.IsAbs(path) || filepath.Clean(path) != path || os.Getenv("VULTIMAIL_AUTH_DIR") != path {
		return nil
	}
	root = path
	return []byte("ok")
}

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
