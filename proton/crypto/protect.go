//go:build !vmfixture

package main

import (
	"bytes"
	"context"
	"os/exec"
	"path/filepath"
	"strings"
	"time"
)

type bounded struct{ data bytes.Buffer }

func (b *bounded) Write(p []byte) (int, error) {
	if len(p)+b.data.Len() > 1<<20 {
		return 0, bytes.ErrTooLarge
	}
	return b.data.Write(p)
}
func protect(data []byte, encrypt bool) []byte {
	ctx, cancel := context.WithTimeout(context.Background(), 60*time.Second)
	defer cancel()
	args := []string{"--no-options", "--batch", "--no-tty", "--output", "-"}
	if encrypt {
		fp := strings.Split(filepath.Base(sessionPath), ".")[1]
		args = append(args, "--recipient", fp, "--encrypt")
	} else {
		args = append(args, "--decrypt")
	}
	cmd := exec.CommandContext(ctx, "/usr/bin/gpg", args...)
	cmd.Stdin = bytes.NewReader(data)
	output := new(bounded)
	cmd.Stdout = output
	if cmd.Run() != nil {
		return nil
	}
	return output.data.Bytes()
}
