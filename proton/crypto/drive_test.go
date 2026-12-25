//go:build vmfixture

package main

import (
	"crypto/sha256"
	"encoding/base64"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

func TestDriveBoundary(t *testing.T) {
	for _, body := range []string{`{"LinkIDs":[]}`, `{"LinkIDs":["one","two"]}`, `{"LinkIDs":[".."]}`, `{"LinkIDs":["one"],"all":true}`} {
		if singleLink.MatchString(body) {
			t.Fatal("invalid deletion scope")
		}
	}
	if driveVolumeDelete.MatchString("/drive/v2/volumes/V/trash") || driveVolumeDelete.MatchString("/drive/v2/volumes/../trash/delete_multiple") {
		t.Fatal("invalid volume route")
	}
	if !driveStorageAllowed("https://cdn.proton.me:443/path?token=value") {
		t.Fatal("trusted HTTPS storage refused")
	}
	for _, url := range []string{"https://user@cdn.proton.me/x", "https://cdn.proton.me:80/x", "https://cdn.proton.me.evil.invalid/x", "https://cdn.proton.me\\@attacker.invalid/x", "http://cdn.proton.me/x", "https://proton.me/x", "https://cdn.proton.me/#a"} {
		data := driveJSON(driveWire{Storage: url, Token: "fixture-block", Method: "GET"})
		if driveStorageAllowed(url) || driveHTTP(&Request{Data: string(data)}) != nil {
			t.Fatal("untrusted storage URL accepted")
		}
	}
	for _, path := range []string{"/drive/shares/../links/a", "/drive/shares/S/files?x", "/drive/shares/S/folders/1/children?Page=0&PageSize=100&foo=bar", "/drive/shares/S/links/abc?foo", "/mail/v4/messages"} {
		if driveRead.MatchString(path) || drivePost.MatchString(path) || drivePut.MatchString(path) {
			t.Fatal("untrusted route accepted")
		}
	}
	if driveCrypto(&Request{Data: `{"Kind":"join","Chunks":["IQ==","WA=="]}`}) == nil {
		t.Fatal("block join failed")
	}
}

// Generate ephemeral OpenPGP material only for the isolated Drive fixtures.
func TestDriveFixture(t *testing.T) {
	dir := os.Getenv("VM_DRIVE_FIXTURE")
	if dir == "" {
		t.Skip("fixture directory required")
	}
	st := fixture[os.FileInfo](t)(os.Lstat(dir))
	if !filepath.IsAbs(dir) || !st.IsDir() || st.Mode().Perm() != 0700 {
		t.Fatal("expected private temporary directory")
	}
	const email = "fixture@example.invalid"
	var policy record
	data := readPrivate(filepath.Join(dir, "policy.json"))
	if json.Unmarshal(data, &policy) != nil || policy["address"] != email || policy["user_id"] != "fixture-owner" || policy["fingerprint"] != strings.Repeat("A", 40) || policy["token"] != strings.Repeat("a", 64) {
		t.Fatal("not a public fixture")
	}
	save := func(name string, data []byte) {
		f := fixture[*os.File](t)(os.CreateTemp(dir, ".drive-"))
		defer os.Remove(f.Name())
		_, err := f.Write(data)
		if f.Close() != nil || err != nil || os.Rename(f.Name(), filepath.Join(dir, name)) != nil {
			t.Fatal("write fixture")
		}
	}
	write := func(path string, payload record) {
		payload["Code"] = 1000
		save(fmt.Sprintf("drive-%x", sha256.Sum256([]byte("GET "+path))), driveJSON(payload))
	}
	key := func(id string) (string, *pgp.KeyRing) {
		secret := fixture[*pgp.Key](t)(pgp.GenerateKey(id, email, "x25519", 0))
		t.Cleanup(func() { secret.ClearPrivateParams() })
		locked := fixture[*pgp.Key](t)(secret.Lock([]byte("pass-" + id)))
		return fixture[string](t)(locked.Armor()), fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(secret))
	}
	addr, address := key("address")
	share, owner := key("share")
	root, node := key("root")
	nested, sub := key("nested")
	leaf, doc := key("file")
	save("addresses.json", driveJSON(record{"Code": 1000, "Addresses": []record{{"ID": "addr", "Email": email, "Status": 1, "Send": 1, "Keys": []record{{"Primary": 1, "Active": 1, "PrivateKey": addr}}}}}))
	save("protonlite-session."+strings.Repeat("A", 40)+".gpg", driveJSON(record{"version": 1, "uid": "fixture-uid", "username": email, "access_token": "fixture-access", "refresh_token": "fixture-refresh", "salted_key_pass": "pass-address"}))
	write("/drive/shares", record{"Shares": []record{{"Type": 1, "ShareID": "S"}}})
	write("/drive/shares/S", record{"ShareID": "S", "LinkID": "R", "AddressID": "addr", "Key": share, "Passphrase": driveWrap(address, []byte("pass-share"), nil)})
	write("/drive/shares/S/links/R", record{"Link": record{"Type": 1, "LinkID": "R", "NodeKey": root, "NodePassphrase": driveWrap(owner, []byte("pass-root"), nil), "FolderProperties": record{"NodeHashKey": driveWrap(node, []byte("hash-key"), node)}}})
	sk := fixture[*pgp.SessionKey](t)(pgp.GenerateSessionKeyAlgo("aes256"))
	packet := fixture[[]byte](t)(doc.EncryptSessionKey(sk))
	file := record{"State": 1, "Type": 2, "LinkID": "D", "Name": driveWrap(node, []byte("sample.txt"), address), "Hash": "hash", "MIMEType": "text/plain", "Size": 13, "NodeKey": leaf, "NodePassphrase": driveWrap(node, []byte("pass-file"), nil), "FileProperties": record{"ActiveRevision": record{"ID": "V"}, "ContentKeyPacket": packet}}
	folder := record{"State": 1, "Type": 1, "LinkID": "F", "Name": driveWrap(node, []byte("Folder"), address), "NodeKey": nested, "NodePassphrase": driveWrap(node, []byte("pass-nested"), nil), "FolderProperties": record{"NodeHashKey": driveWrap(sub, []byte("nested-hash"), sub)}}
	write("/drive/shares/S/folders/R/children?Page=0&PageSize=100", record{"Links": []record{file, folder, {"State": 0}}})
	write("/drive/shares/S/folders/F/children?Page=0&PageSize=100", record{"Links": []record{{"State": 1, "LinkID": "child", "Type": 2, "Name": driveWrap(sub, []byte("Nested.txt"), address)}}})
	if _, ok := policy["drive_shares"]; ok {
		public, audience := key("public")
		versions, archive := key("versions")
		newFolder := func(name, id, keyName, key string, parent, child *pgp.KeyRing) record {
			return record{"State": 1, "Type": 1, "LinkID": id, "Name": driveWrap(parent, []byte(name), address), "NodeKey": key, "NodePassphrase": driveWrap(parent, []byte("pass-"+keyName), nil), "FolderProperties": record{"NodeHashKey": driveWrap(child, []byte("folder-hash"), child)}}
		}
		published := newFolder("Public", "P", "public", public, node, audience)
		published["SharingDetails"] = record{"ShareID": "A"}
		write("/drive/shares/S/folders/R/children?Page=0&PageSize=100", record{"Links": []record{folder, published}})
		write("/drive/shares/A", record{"Type": 2, "ShareID": "A", "LinkID": "P", "Creator": email, "AddressID": "addr", "Key": share, "Passphrase": driveWrap(address, []byte("pass-share"), nil), "PassphraseSignature": driveSign(address, []byte("pass-share"))})
		write("/drive/v2/shares/A/members", record{"Members": []record{{"Email": "read@example.invalid", "Permissions": 4, "MemberID": "READ"}, {"Email": "admin@example.invalid", "Permissions": 22, "MemberID": "ADMIN"}}})
		write("/drive/v2/shares/A/invitations", record{"Invitations": []record{{"InviteeEmail": "pending@example.invalid", "Permissions": 6, "InvitationID": "WAIT"}}})
		write("/drive/v2/shares/A/external-invitations", record{"ExternalInvitations": []record{}})
		write("/drive/shares/A/urls", record{"ShareURLs": []record{{"Token": "hidden-link"}}})
		keys := fixture[*pgp.Key](t)(pgp.NewKeyFromArmored(leaf))
		pub := fixture[string](t)(keys.GetArmoredPublicKey())
		save("keys.json", driveJSON(record{"Code": 1000, "RecipientType": 1, "Keys": []record{{"PublicKey": pub}}}))
		file["Name"] = driveWrap(sub, []byte("sample.txt"), address)
		file["NodePassphrase"] = driveWrap(sub, []byte("pass-file"), nil)
		write("/drive/shares/S/folders/F/children?Page=0&PageSize=100", record{"Links": []record{file, newFolder("VultiMail Versions", "T", "versions", versions, sub, archive)}})
		for _, id := range []string{"T", "P"} {
			write("/drive/shares/S/folders/"+id+"/children?Page=0&PageSize=100", record{"Links": []record{}})
		}
	}
	blocks := []record{}
	for i, part := range []string{"first ", "second!"} {
		url := fmt.Sprintf("https://cdn.proton.me/%d", i)
		raw := fixture[[]byte](t)(sk.Encrypt(pgp.NewPlainMessage([]byte(part))))
		digest := sha256.Sum256(raw)
		blocks = append(blocks, record{"Index": i + 1, "BareURL": url, "Token": "fixture-block", "Hash": base64.StdEncoding.EncodeToString(digest[:])})
		save(fmt.Sprintf("drive-%x", sha256.Sum256([]byte("GET "+url))), raw)
	}
	blocks[0], blocks[1] = blocks[1], blocks[0]
	write("/drive/shares/S/files/D/revisions/V?FromBlockIndex=1&PageSize=50", record{"Revision": record{"ID": "V", "Blocks": blocks}})
}
