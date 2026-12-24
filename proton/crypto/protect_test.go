//go:build !vmfixture

package main

import (
	"bytes"
	"errors"
	"io"
	"testing"
)

func TestBoundedOutput(t *testing.T) {
	// Exercise io.Copy's fallback path, including its ReaderFrom optimization.
	// No external command or session is involved.
	var out bounded
	input := struct{ io.Reader }{bytes.NewReader(make([]byte, (1<<20)+1))}
	n, err := io.Copy(&out, input)
	if !errors.Is(err, bytes.ErrTooLarge) || n != 1<<20 || out.data.Len() != 1<<20 {
		t.Fatalf("copy exceeded the limit or stopped early: %d, %v", n, err)
	}
}
