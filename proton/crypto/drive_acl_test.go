//go:build vmfixture

package main

import (
	"bufio"
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"net"
	"os"
	"os/exec"
	"path/filepath"
	"strings"
	"testing"
	"time"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// Only the isolated owner with synthetic HTTP, account and storage fixtures.
func startDriveFixture(t *testing.T, scope record, prepare ...func(string)) (string, func(string, record), func(string, record) record) {
	t.Helper()
	bin := os.Getenv("VULTIMAIL_AUTH_MOCK_BIN")
	if bin == "" {
		t.Skip("mock-linked owner required")
	}
	if !filepath.IsAbs(bin) || filepath.Base(bin) != "vultimail-auth-mock" {
		t.Fatal("invalid fixture binary")
	}
	dir := fixture[string](t)(os.MkdirTemp("/tmp", "vm-drive-"))
	t.Cleanup(func() { os.RemoveAll(dir) })
	t.Setenv("VM_DRIVE_FIXTURE", dir)
	write := func(name string, value record) {
		t.Helper()
		if err := os.WriteFile(filepath.Join(dir, name), driveJSON(value), 0600); err != nil {
			t.Fatal(err)
		}
	}
	key := strings.Repeat("a", 64)
	policy := record{"fingerprint": strings.Repeat("A", 40), "token": key, "user_id": "fixture-owner", "address": "fixture@example.invalid", "mail": true, "blocked_senders": []string{}}
	for key, value := range scope {
		policy[key] = value
	}
	write("policy.json", policy)
	write("users.json", record{"Code": 1000, "User": record{"ID": "fixture-owner"}})
	TestDriveFixture(t)
	for _, setup := range prepare {
		setup(dir)
	}
	cmd := exec.Command(bin)
	cmd.Env = []string{"VULTIMAIL_AUTH_DIR=" + dir, "VULTIMAIL_MOCK_DIR=" + dir, "VM_EVENT_CAPTURE=1", "VM_CLEANUP_CAPTURE=1", "VM_MAIL_CAPTURE=1", "VM_FILTER_CAPTURE=1", "VM_MAIL_PAGES=1", "VM_LABEL_CAPTURE=1", "VM_BULK=1"}
	if err := cmd.Start(); err != nil {
		t.Fatal(err)
	}
	t.Cleanup(func() { cmd.Process.Kill(); cmd.Wait() })
	path := filepath.Join(dir, "socket")
	for i := 0; i < 500; i++ {
		if _, err := os.Stat(path); err == nil {
			break
		}
		time.Sleep(10 * time.Millisecond)
	}
	call := func(op string, args record) record {
		t.Helper()
		conn := fixture[net.Conn](t)(net.DialTimeout("unix", path, 3*time.Second))
		defer conn.Close()
		conn.SetDeadline(time.Now().Add(10 * time.Second))
		if err := json.NewEncoder(conn).Encode([]any{key, op, args}); err != nil {
			t.Fatal(err)
		}
		data := fixture[[]byte](t)(bufio.NewReader(conn).ReadBytes('\n'))
		for _, bad := range []string{"PGP ", "hidden-link", "pass-share", "KeyPacket", "READ", "ADMIN", "WAIT"} {
			if bytes.Contains(data, []byte(bad)) {
				t.Fatal("private information in ACL response")
			}
		}
		var result record
		if err := json.Unmarshal(data, &result); err != nil {
			t.Fatal(err)
		}
		return result
	}
	return dir, write, call
}

func TestDriveACL(t *testing.T) {
	dir, write, call := startDriveFixture(t, record{"drive_root": "Folder", "drive_grants": []string{"tree", "upload", "download", "file_edit", "shares", "acl"}, "drive_shares": record{"team": "Public"}})
	route := func(method, endpoint string) string {
		return fmt.Sprintf("drive-%x", sha256.Sum256([]byte(method+" /drive/v2/shares/A/"+endpoint)))
	}
	const op = "manage_drive_acl"
	list := call("list_drive_acl", record{"destination": "team"})
	if list["public_links"] != float64(1) || len(list["access"].([]any)) != 3 {
		t.Fatal("missing access information")
	}
	if call("list_drive_acl", record{"destination": "Public"}) != nil {
		t.Fatal("raw path accepted")
	}
	for _, target := range []string{"fixture", "admin", "absent"} {
		if call(op, record{"destination": "team", "action": "revoke", "email": target + "@example.invalid"}) != nil {
			t.Fatal("non-revocable user")
		}
	}
	approve := func(req record) {
		t.Helper()
		delete(req, "confirmation")
		review := call(op, req)
		if review["requires_confirmation"] != true || review["email"] != req["email"] || review["role"] != req["role"] {
			t.Fatal("incorrect review for", req["action"])
		}
		req["confirmation"] = review["confirmation"]
	}
	change := record{"destination": "team", "action": "change", "role": "editor", "email": "read@example.invalid"}
	approve(change)
	change["email"] = "other@example.invalid"
	if call(op, change) != nil {
		t.Fatal("edited approval accepted")
	}
	change["email"] = "read@example.invalid"
	if call(op, change) != nil {
		t.Fatal("consumed token accepted")
	}
	approve(change)
	write(route("GET", "external-invitations"), record{"Code": 1000, "ExternalInvitations": []record{{"ExternalInvitationID": "x", "InviteeEmail": "different@example.invalid", "Permissions": 4}}})
	if call(op, change) != nil {
		t.Fatal("changed audience accepted")
	}
	for _, scenario := range []struct {
		method, path string
		req          record
	}{
		{"PUT", "members/READ", change},
		{"DELETE", "invitations/WAIT", record{"destination": "team", "action": "revoke", "role": "", "email": "pending@example.invalid"}},
		{"POST", "invitations", record{"destination": "team", "action": "grant", "role": "viewer", "email": "new@example.invalid"}},
		{"POST", "external-invitations", record{"destination": "team", "action": "grant", "role": "editor", "email": "external@example.invalid"}},
	} {
		target := route(scenario.method, scenario.path)
		write(target, record{"Code": 1000})
		if scenario.path == "external-invitations" {
			write("keys.json", record{"Code": 1000, "RecipientType": 2, "Keys": []record{}})
		}
		approve(scenario.req)
		body := filepath.Join(dir, target+".request")
		if _, err := os.Stat(body); !os.IsNotExist(err) {
			t.Fatal("preview issued a write")
		}
		if call(op, scenario.req)["submitted"] != true {
			t.Fatal("not submitted", scenario.method, scenario.path)
		}
		if call(op, scenario.req) != nil {
			t.Fatal("repeated request succeeded")
		}
		data := fixture[[]byte](t)(os.ReadFile(body))
		if scenario.method == "PUT" && string(data) != `{"Permissions":6}` {
			t.Fatal("wrong permission change")
		}
		if scenario.method == "DELETE" && len(data) != 0 {
			t.Fatal("unexpected deletion body")
		}
		if scenario.method == "POST" {
			if bytes.Contains(data, []byte("pass-share")) || !bytes.Contains(data, []byte("Signature")) || !bytes.Contains(data, []byte(scenario.req["email"].(string))) {
				t.Fatal("bad invitation")
			}
		}
	}
}

func TestDriveInvitationSigning(t *testing.T) {
	requirePacketMock(t)
	account := fixture[*pgp.Key](t)(pgp.GenerateKey("Creator", "creator@example.invalid", "x25519", 0))
	recipient := fixture[*pgp.Key](t)(pgp.GenerateKey("Member", "member@example.invalid", "x25519", 0))
	owner := fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(account))
	member := fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(recipient))
	defer owner.ClearPrivateParams()
	defer member.ClearPrivateParams()
	secret := []byte("synthetic-share-pass")
	q := struct {
		Kind                        string
		Node                        driveKey
		Context, Public, Data, Hash string
	}{Kind: "signed_rewrap", Node: driveKey{lockedFixtureKey(t, account), []byte(packetFixturePass)}, Context: "drive.share-member.inviter", Public: fixture[string](t)(recipient.GetArmoredPublicKey()), Data: driveWrap(owner, secret, nil), Hash: driveSign(owner, secret)}
	rewrap := func() []byte {
		return operation(&Request{Op: "pgp_packets", Data: string(fixture[[]byte](t)(json.Marshal(q)))})
	}
	var packet struct{ Packet, Signature []byte }
	if json.Unmarshal(rewrap(), &packet) != nil {
		t.Fatal("failed to sign invitation")
	}
	context := pgp.NewVerificationContext("drive.share-member.inviter", true, 0)
	if err := owner.VerifyDetachedWithContext(pgp.NewPlainMessage(packet.Packet), pgp.NewPGPSignature(packet.Signature), pgp.GetUnixTime(), context); err != nil {
		t.Fatal(err)
	}
	sk := fixture[*pgp.SessionKey](t)(member.DecryptSessionKey(packet.Packet))
	defer sk.Clear()
	msg := fixture[*pgp.PGPMessage](t)(pgp.NewPGPMessageFromArmored(q.Data))
	split := fixture[*pgp.PGPSplitMessage](t)(msg.SplitMessage())
	if !bytes.Equal(fixture[*pgp.PlainMessage](t)(sk.Decrypt(split.GetBinaryDataPacket())).GetBinary(), secret) {
		t.Fatal("wrong share passphrase")
	}
	q.Hash = driveSign(member, secret)
	if rewrap() != nil {
		t.Fatal("untrusted passphrase signature accepted")
	}
}
