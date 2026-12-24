//go:build vmfixture

package main

import "bytes"

// Synthetic data only. This implementation is always linked with the no-network mock.
func protect(data []byte, encrypt bool) []byte {
	if !bytes.Contains(data, []byte("fixture-uid")) {
		return nil
	}
	return data
}
