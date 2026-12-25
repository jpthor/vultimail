//go:build vmfixture

package main

import (
	"bytes"
	"crypto/sha256"
	"encoding/json"
	"fmt"
	"os"
	"path/filepath"
	"strings"
	"testing"

	pgp "github.com/ProtonMail/gopenpgp/v2/crypto"
)

// Simulate an encrypted tree using the public mock token. Captured writes
// are local fixture files. The mock has no network implementation.
func TestDriveTree(t *testing.T) {
	const (
		base   = "/drive/shares/S"
		root   = "GET " + base + "/folders/R/children?Page=0&PageSize=100"
		child  = "GET " + base + "/folders/F/children?Page=0&PageSize=100"
		move   = "PUT " + base + "/links/D/move"
		remove = "POST " + base + "/folders/R/delete_multiple"
		create = "POST " + base + "/folders"
	)
	dir, write, call := startDriveFixture(t, record{"drive_root": "/", "drive_grants": []string{"tree", "upload", "download", "file_edit", "tree_write"}})
	key := func(route string) string { return fmt.Sprintf("drive-%x", sha256.Sum256([]byte(route))) }
	read := func(filename string) record {
		t.Helper()
		var out record
		if json.Unmarshal(readPrivate(filepath.Join(dir, filename)), &out) != nil {
			t.Fatalf("missing fixture %s", filename)
		}
		return out
	}
	capture := func(route string) record {
		t.Helper()
		file := key(route) + ".request"
		out := read(file)
		if err := os.Remove(filepath.Join(dir, file)); err != nil {
			t.Fatal(err)
		}
		return out
	}
	reject := func(op string, args record) {
		t.Helper()
		if call(op, args) != nil {
			t.Fatalf("unexpected success %s", op)
		}
		matches := fixture[[]string](t)(filepath.Glob(filepath.Join(dir, "*.request")))
		if len(matches) != 0 {
			t.Fatalf("write issued on rejected %s", op)
		}
	}
	ack := func(route string) { write(key(route), record{"Code": 1000}) }
	// A 50-block page is not evidence of EOF. Refuse a missing page or
	// discontinuity before returning any data.
	const revision = "GET " + base + "/files/D/revisions/V?FromBlockIndex="
	first := key(revision + "1&PageSize=50")
	next := key(revision + "51&PageSize=50")
	original := read(first)
	example := original["Revision"].(record)["Blocks"].([]any)[1].(record)
	blocks := []record{}
	for i := 1; i <= 50; i++ {
		blocks = append(blocks, record{"Index": i, "BareURL": example["BareURL"], "Token": example["Token"], "Hash": example["Hash"]})
	}
	write(first, record{"Code": 1000, "Blocks": blocks})
	reject("download_file", record{"path": "sample.txt"})
	write(next, record{"Code": 1000, "Blocks": []record{example}})
	reject("download_file", record{"path": "sample.txt"})
	originalID := example["Index"]
	example["Index"] = 51
	write(next, record{"Code": 1000, "Blocks": []record{example}})
	if call("download_file", record{"path": "sample.txt"})["sha256"] != fmt.Sprintf("%x", sha256.Sum256([]byte(strings.Repeat("first ", 51)))) {
		t.Fatal("missing blocks after page boundary")
	}
	example["Index"] = originalID
	write(first, original)
	listing := func(filename string, rows ...record) {
		if rows == nil {
			rows = []record{}
		}
		write(filename, record{"Code": 1000, "Links": rows})
	}
	items := func(result record) []any {
		t.Helper()
		rows, ok := result["items"].([]any)
		if !ok {
			t.Fatal("missing listing")
		}
		return rows
	}
	tags := func() map[string]string {
		out := map[string]string{}
		for _, item := range items(call("drive", record{})) {
			row := item.(record)
			if row["etag"] != row["file_id"] || len(row["etag"].(string)) != 64 {
				t.Fatal("missing file or directory handle")
			}
			out[row["name"].(string)] = row["etag"].(string)
		}
		return out
	}
	list := read(key(root))["Links"].([]any)
	file, folder := list[0].(record), list[1].(record)
	write(first, record{"Code": 1000, "Blocks": []record{}})
	reject("download_file", record{"path": "sample.txt"})
	reject("search_files", record{"query": "bad\nquery"})
	priorSize := file["Size"]
	file["Size"] = 0
	listing(key(root), file, folder)
	empty := call("download_file", record{"path": "sample.txt"})
	if empty["base64"] != "" || empty["sha256"] != fmt.Sprintf("%x", sha256.Sum256(nil)) {
		t.Fatal("empty file did not round-trip")
	}
	file["Size"] = priorSize
	write(first, original)
	folder["Hash"] = "folder-hash"
	listing(key(root), file, folder)
	listing(key(child))
	lookup := tags()
	tag, folderTag := lookup["sample.txt"], lookup["Folder"]
	if tag == "" || folderTag == "" {
		t.Fatal("missing entries")
	}
	reject("move_file", record{"path": "sample.txt", "destination": "folder", "etag": tag})
	reject("move_directory", record{"path": "Folder", "destination": "Folder/child", "etag": folderTag})
	reject("move_file", record{"path": "sample.txt", "destination": "elsewhere", "etag": folderTag})
	reject("trash_file", record{"path": "Folder", "file_id": folderTag})
	reject("delete_resource", record{"service": "drive", "path": "Folder", "etag": folderTag})
	reject("delete_directory", record{"path": "Folder", "etag": folderTag, "confirm_path": "folder"})
	reject("create_directory", record{"path": "../b"})
	reject("upload_file", record{"path": "sample.txt", "etag": tag, "content_base64": "!!"})
	reject("restore_drive_item", record{"path": "sample.txt", "destination": "a", "etag": tag})
	if len(items(call("list_drive_trash", record{}))) != 0 {
		t.Fatal("empty recovery")
	}
	props := file["FileProperties"].(record)["ActiveRevision"].(record)
	props["ID"] = "changed"
	listing(key(root), file, folder)
	reject("trash_drive_item", record{"path": "sample.txt", "etag": tag})
	props["ID"] = "V"
	listing(key(root), file, folder)
	rootLink := read(key("GET " + base + "/links/R"))["Link"].(record)
	unlock := func(link record, pass string) *pgp.KeyRing {
		r := driveRing(driveKey{link["NodeKey"].(string), []byte(pass)})
		if r == nil {
			t.Fatal("temporary test key unavailable")
		}
		t.Cleanup(r.ClearPrivateParams)
		return r
	}
	owner, nested := unlock(rootLink, "pass-root"), unlock(folder, "pass-nested")
	write(key(create), record{"Code": 1000, "Folder": record{"ID": "Created"}})
	if call("create_directory", record{"path": "New"})["path"] != "New" {
		t.Fatal("mkdir")
	}
	if got := capture(create); got["ParentLinkID"] != "R" || string(driveOpen(owner, got["Name"].(string))) != "New" {
		t.Fatal("wrong created folder")
	}
	if call("copy_directory", record{"path": "Folder", "destination": "Copy", "etag": folderTag})["entries"] != float64(1) {
		t.Fatal("copy tree")
	}
	capture(create)
	rename := "PUT " + base + "/links/F/rename"
	ack(rename)
	if call("move_directory", record{"path": "Folder", "destination": "Changed", "etag": folderTag})["path"] != "Changed" {
		t.Fatal("rename")
	}
	if got := capture(rename); got["OriginalHash"] != "folder-hash" || string(driveOpen(owner, got["Name"].(string))) != "Changed" {
		t.Fatal("directory rename guard")
	}
	// Volume-backed accounts first trash the exact reviewed link, then
	// permanently delete that one link only on a matching acknowledgement.
	shareFile := key("GET /drive/shares/S")
	shareInfo := read(shareFile)
	shareInfo["VolumeID"] = "vol"
	write(shareFile, shareInfo)
	trash := "POST /drive/v2/volumes/vol/trash_multiple"
	purge := "POST /drive/v2/volumes/vol/trash/delete_multiple"
	volumeTags := tags()
	dirArgs := record{"path": "Folder", "confirm_path": "Folder", "etag": volumeTags["Folder"]}
	reject("delete_directory", record{"path": "Folder", "confirm_path": "Folder", "etag": folderTag})
	ackLink := func(route, id string, code int) {
		write(key(route), record{"Code": 1001, "Responses": []record{{"LinkID": id, "Response": record{"Code": code}}}})
	}
	for _, id := range []string{"other", ""} {
		ackLink(trash, id, 1000)
		if got := call("delete_directory", dirArgs); got["write_error"] != "drive-trash" {
			t.Fatal("unbound trash reply", got)
		}
		capture(trash)
		noMailMutation(t, dir, key(purge), key(remove))
	}
	ackLink(trash, "F", 1000)
	ackLink(purge, "F", 2501)
	if got := call("delete_directory", dirArgs); got["write_error"] != "drive-purge" || got["code"] != float64(2501) {
		t.Fatal("missing partial failure", got)
	}
	capture(trash)
	capture(purge)
	for _, id := range []string{"F", "D"} {
		ackLink(trash, id, 1000)
		ackLink(purge, id, 1000)
		if id == "F" {
			if call("delete_directory", dirArgs)["deleted_tree"] != "Folder" {
				t.Fatal("volume folder delete")
			}
		} else if call("delete_resource", record{"service": "drive", "path": "sample.txt", "etag": volumeTags["sample.txt"]})["deleted"] != "sample.txt" {
			t.Fatal("volume file delete")
		}
		for _, route := range []string{trash, purge} {
			body := capture(route)
			ids := body["LinkIDs"].([]any)
			if len(body) != 1 || len(ids) != 1 || ids[0] != id {
				t.Fatal("wrong volume scope")
			}
		}
	}
	noMailMutation(t, dir, key(remove))
	delete(shareInfo, "VolumeID")
	write(shareFile, shareInfo)
	batch := func(id string) {
		write(key(remove), record{"Code": 1001, "Responses": []record{{"ID": id, "Response": record{"Code": 1000, "Error": nil}}}})
	}
	write(key(remove), record{"Code": 1001, "Responses": []record{{"LinkID": "F", "Response": record{"Code": 2011, "Error": "private"}}}})
	failure := call("delete_directory", record{"path": "Folder", "confirm_path": "Folder", "etag": folderTag})
	if failure["write_error"] != "drive-acknowledgement" || failure["code"] != float64(2011) || len(failure) != 3 {
		t.Fatalf("unsafe deletion response: %v", failure)
	}
	capture(remove)
	write(key(remove), record{"Code": 0, "HTTP": 422, "Responses": []record{{"LinkID": "D", "Response": record{"Code": 1000}}}})
	failure = call("delete_resource", record{"service": "drive", "path": "sample.txt", "etag": tag})
	if failure["write_error"] != "drive-delete" || failure["http"] != float64(422) || len(failure) != 3 {
		t.Fatalf("unsafe status: %v", failure)
	}
	capture(remove)
	batch("F")
	if call("delete_directory", record{"path": "Folder", "confirm_path": "Folder", "etag": folderTag})["deleted_tree"] != "Folder" {
		t.Fatal("delete tree")
	}
	if capture(remove)["LinkIDs"].([]any)[0] != "F" {
		t.Fatal("wrong folder")
	}
	batch("D")
	if call("delete_resource", record{"service": "drive", "path": "sample.txt", "etag": tag})["deleted"] != "sample.txt" {
		t.Fatal("delete file")
	}
	if capture(remove)["LinkIDs"].([]any)[0] != "D" {
		t.Fatal("wrong file")
	}
	ack(move)
	if call("move_file", record{"path": "sample.txt", "destination": "Folder/moved.txt", "etag": tag})["path"] != "Folder/moved.txt" {
		t.Fatal("move")
	}
	req := capture(move)
	if req["ParentLinkID"] != "F" || string(driveOpen(nested, req["Name"].(string))) != "moved.txt" || string(driveOpen(nested, req["NodePassphrase"].(string))) != "pass-file" {
		t.Fatal("wrong move parent")
	}
	packet := func(row record) []byte {
		msg := fixture[*pgp.PGPMessage](t)(pgp.NewPGPMessageFromArmored(row["NodePassphrase"].(string)))
		return fixture[*pgp.PGPSplitMessage](t)(msg.SplitMessage()).GetBinaryDataPacket()
	}
	if !bytes.Equal(packet(file), packet(req)) {
		t.Fatal("move changed encrypted passphrase payload")
	}
	folder["Name"] = driveWrap(owner, []byte("VultiMail Recovery"), owner)
	listing(key(root), file, folder)
	recovery := call("trash_drive_item", record{"path": "sample.txt", "etag": tag})["path"].(string)
	req = capture(move)
	if !strings.HasPrefix(recovery, "VultiMail Recovery/") || !strings.HasSuffix(recovery, "-sample.txt") {
		t.Fatal("recovery name")
	}
	restored := record{}
	for k, v := range file {
		restored[k] = v
	}
	restored["Name"], restored["NodePassphrase"] = req["Name"], req["NodePassphrase"]
	listing(key(root), folder)
	listing(key(child), restored)
	page := items(call("list_drive_trash", record{}))
	if len(page) != 1 || page[0].(record)["path"] != recovery {
		t.Fatal("recovery listing")
	}
	reject("restore_drive_item", record{"path": recovery, "destination": "sample.txt", "etag": tag})
	if call("restore_drive_item", record{"path": recovery, "destination": "sample.txt", "etag": page[0].(record)["etag"]})["path"] != "sample.txt" {
		t.Fatal("restore")
	}
	if got := capture(move); got["ParentLinkID"] != "R" || string(driveOpen(owner, got["NodePassphrase"].(string))) != "pass-file" {
		t.Fatal("restored key")
	}

	// The mock exposes the emptied source slot only after moving the old link.
	folder["Name"] = driveWrap(owner, []byte("VultiMail Versions"), owner)
	listing(key(root), file, folder)
	listing(key(child))
	listing(key(root)+".changed", folder)
	if err := os.WriteFile(filepath.Join(dir, key(root)+".after"), []byte(strings.TrimPrefix(key(move), "drive-")), 0600); err != nil {
		t.Fatal(err)
	}
	write(key("POST "+base+"/files"), record{"Code": 1000, "File": record{"ID": "N", "RevisionID": "W"}})
	write(key("GET "+base+"/links/N/revisions/W/verification"), record{"Code": 1000, "VerificationCode": []byte("check")})
	const dest = "https://cdn.proton.me/test"
	write(key("POST /drive/blocks"), record{"Code": 1000, "UploadLinks": []record{{"BareURL": dest, "Token": "fixture-block"}}})
	ack("POST " + dest)
	ack("PUT " + base + "/files/N/revisions/W")
	replaced := call("upload_file", record{"path": "sample.txt", "content": "replacement", "etag": tag})
	if replaced["new_link"] != true || !strings.HasPrefix(replaced["previous"].(string), "VultiMail Versions/") {
		t.Fatal("versioned replacement")
	}
	if got := capture(move); got["ParentLinkID"] != "F" || string(driveOpen(nested, got["Name"].(string))) != strings.TrimPrefix(replaced["previous"].(string), "VultiMail Versions/") {
		t.Fatal("version link")
	}
	if got := capture("POST " + base + "/files"); got["ParentLinkID"] != "R" || string(driveOpen(owner, got["Name"].(string))) != "sample.txt" {
		t.Fatal("replacement parent")
	}
}

// A request one byte past the 4 MiB boundary must produce two uploads.
// Check the actual wire bytes independently of the Blood manifest builder.
func TestDriveUploadManifest(t *testing.T) {
	dir, write, call := startDriveFixture(t, record{"drive_root": "/", "drive_grants": []string{"tree", "upload", "download", "file_edit", "tree_write"}})
	key := func(route string) string { return fmt.Sprintf("drive-%x", sha256.Sum256([]byte(route))) }
	request := func(route string) []byte {
		return fixture[[]byte](t)(os.ReadFile(filepath.Join(dir, key(route)+".request")))
	}
	const create = "POST /drive/shares/S/files"
	const blocks = "POST /drive/blocks"
	const commit = "PUT /drive/shares/S/files/N/revisions/W"
	challenge := []byte("check")
	write(key(create), record{"Code": 1000, "File": record{"ID": "N", "RevisionID": "W"}})
	write(key("GET /drive/shares/S/links/N/revisions/W/verification"), record{"Code": 1000, "VerificationCode": challenge})
	destinations := []string{"https://cdn.proton.me/first", "https://cdn.proton.me/second"}
	var links []record
	for _, dest := range destinations {
		links = append(links, record{"BareURL": dest, "Token": "fixture-block"})
		write(key("POST "+dest), record{"Code": 1000})
	}
	write(key(blocks), record{"Code": 1000, "UploadLinks": links})
	write(key(commit), record{"Code": 1000})
	if call("upload_file", record{"path": "two.dat", "content": strings.Repeat("x", 4<<20) + "y"})["created"] != true {
		t.Fatal("multi-part upload")
	}
	var registration struct {
		BlockList []struct {
			Index, Size  int
			Hash         []byte
			EncSignature string
			Verifier     struct{ Token []byte }
		}
	}
	if json.Unmarshal(request(blocks), &registration) != nil || len(registration.BlockList) != 2 {
		t.Fatal("missing registration")
	}
	var digests []byte
	for i, dest := range destinations {
		body := request("POST " + dest)
		info := registration.BlockList[i]
		sum := sha256.Sum256(body)
		digests = append(digests, sum[:]...)
		if len(body) < len(challenge) || info.Index != i+1 || info.Size != len(body) || info.EncSignature == "" || !bytes.Equal(info.Hash, sum[:]) {
			t.Fatal("bad block metadata")
		}
		check := bytes.Clone(challenge)
		for j := range check {
			check[j] ^= body[j]
		}
		if !bytes.Equal(info.Verifier.Token, check) {
			t.Fatal("bad challenge response")
		}
	}
	var signed struct{ ManifestSignature string }
	if json.Unmarshal(request(commit), &signed) != nil {
		t.Fatal("invalid finalization")
	}
	var addresses struct {
		Addresses []struct{ Keys []struct{ PrivateKey string } }
	}
	if json.Unmarshal(fixture[[]byte](t)(os.ReadFile(filepath.Join(dir, "addresses.json"))), &addresses) != nil {
		t.Fatal("fixture signer")
	}
	signer := fixture[*pgp.Key](t)(pgp.NewKeyFromArmored(addresses.Addresses[0].Keys[0].PrivateKey))
	public := fixture[*pgp.Key](t)(pgp.NewKeyFromArmored(fixture[string](t)(signer.GetArmoredPublicKey())))
	ring := fixture[*pgp.KeyRing](t)(pgp.NewKeyRing(public))
	signature := fixture[*pgp.PGPSignature](t)(pgp.NewPGPSignatureFromArmored(signed.ManifestSignature))
	if err := ring.VerifyDetached(pgp.NewPlainMessage(digests), signature, pgp.GetUnixTime()); err != nil {
		t.Fatalf("invalid ordered manifest signature: %v", err)
	}
}
