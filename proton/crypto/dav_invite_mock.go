//go:build vmfixture

package main

import (
	"os"
	"path/filepath"
)

func postInvite(origin, proof string) string {
	if origin != "https://family.example.invalid" || os.WriteFile(filepath.Join(root, "invite-proof"), []byte(proof), 0600) != nil {
		return ""
	}
	return "family-test"
}
