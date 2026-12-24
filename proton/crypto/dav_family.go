package main

import (
	"crypto/ed25519"
	"crypto/sha256"
	"encoding/hex"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"regexp"
	"strings"
	"syscall"
	"time"
)

var familyAddress = regexp.MustCompile(`^[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+$`)

// Receiver runs without an owner, session, or signing key. This store holds
// pending labels only. It cannot create devices or activate accounts.
func familyVault(raw json.RawMessage) []byte {
	var req struct{ Action, Proof, Address, Label string }
	dir := os.Getenv("VULTIDAV_FAMILY_DIR")
	if !filepath.IsAbs(dir) || filepath.Clean(dir) != dir || os.Geteuid() == 0 || json.Unmarshal(raw, &req) != nil {
		return nil
	}
	info, err := os.Lstat(dir)
	if err != nil || !info.IsDir() || info.Mode().Perm() != 0700 || int(info.Sys().(*syscall.Stat_t).Uid) != os.Geteuid() {
		return nil
	}
	cfg := readPrivate(filepath.Join(dir, "family.json"))
	var policy struct {
		Origin, Sender, Auth string
		PublicKey            string `json:"public_key"`
		Accounts             map[string]string
	}
	if json.Unmarshal(cfg, &policy) != nil || !validInviteOrigin(policy.Origin) || policy.Auth != "" && !validInviteOrigin(policy.Auth) || !familyAddress.MatchString(policy.Sender) || len(policy.Sender) > 254 || len(policy.Accounts) > 16 {
		return nil
	}
	key, err := hex.DecodeString(policy.PublicKey)
	if err != nil || len(key) != ed25519.PublicKeySize {
		return nil
	}
	if req.Action == "verify" {
		text, sig, ok := strings.Cut(req.Proof, ".")
		if !ok || len(req.Proof) > 4096 {
			return nil
		}
		data, err := hex.DecodeString(text)
		if err != nil || !json.Valid(data) {
			return nil
		}
		signature, err := hex.DecodeString(sig)
		if err != nil || !ed25519.Verify(key, data, signature) {
			return nil
		}
		origin := policy.Origin
		if policy.Auth != "" {
			origin = policy.Auth
		}
		result, _ := json.Marshal(map[string]any{"claims": json.RawMessage(data), "sender": policy.Sender, "origin": origin, "now": time.Now().Unix(), "policy": fmt.Sprintf("%x", sha256.Sum256(cfg))})
		return result
	}
	if req.Action != "config" && req.Action != "register" {
		return nil
	}
	db := openInviteStore(filepath.Join(dir, ".members.sqlite"))
	if db == nil {
		return nil
	}
	defer db.close()
	if !db.exec("BEGIN IMMEDIATE") || !db.exec("CREATE TABLE IF NOT EXISTS members (label TEXT PRIMARY KEY, address TEXT UNIQUE COLLATE NOCASE, origin TEXT)") {
		return nil
	}
	names := map[string]string{}
	labels := map[string]string{}
	record := func(label, addr string) bool {
		if !inviteLabel.MatchString(label) || !familyAddress.MatchString(addr) || len(addr) > 254 {
			return false
		}
		folded := strings.ToLower(addr)
		if names[folded] != "" && names[folded] != label || labels[label] != "" && labels[label] != folded {
			return false
		}
		names[folded] = label
		labels[label] = folded
		return len(labels) <= 16
	}
	for label, address := range policy.Accounts {
		if !record(label, address) {
			return nil
		}
	}
	for i := 0; i <= 16; i++ {
		row, ok := db.run("SELECT label,address,origin FROM members ORDER BY label LIMIT 1 OFFSET ?", fmt.Sprint(i))
		if !ok {
			return nil
		}
		if row == nil {
			break
		}
		if row[2] != policy.Origin || !record(row[0], row[1]) {
			return nil
		}
	}
	if req.Action == "config" {
		if !db.exec("COMMIT") {
			return nil
		}
		return cfg
	}
	if req.Proof != fmt.Sprintf("%x", sha256.Sum256(cfg)) || !familyAddress.MatchString(req.Address) {
		return nil
	}
	if label := names[strings.ToLower(req.Address)]; label != "" {
		return []byte(label)
	}
	if !record(req.Label, req.Address) {
		return nil
	}
	if _, err = os.Lstat(filepath.Join(dir, req.Label)); !os.IsNotExist(err) {
		return nil
	}
	if !db.exec("INSERT INTO members VALUES(?,?,?)", req.Label, req.Address, policy.Origin) || !db.exec("COMMIT") {
		return nil
	}
	return []byte(req.Label)
}
