"""Ephemeral encrypted Drive tree through the isolated mock transport."""

import base64
import hashlib
import json
import os
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from auth_fixture import TOKEN, prepare

MOCK = os.getenv("VULTIMAIL_AUTH_MOCK_BIN")
CHILDREN = "/drive/shares/S/folders/R/children?Page=0&PageSize=100"
REV = "/drive/shares/S/files/D/revisions/V?FromBlockIndex=1&PageSize=50"


@unittest.skipUnless(MOCK, "requires mock-linked native owner")
class DriveTests(unittest.TestCase):
    def setUp(self):
        self.assertEqual(Path(MOCK).resolve().name, "vultimail-auth-mock")
        tmp = tempfile.TemporaryDirectory(dir="/tmp")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.env = prepare(self.root)
        self.sock = self.root / "socket"

    def start(self, *grants, root="/", **policy):
        path = self.root / "policy.json"
        path.write_text(
            json.dumps(
                dict(
                    json.loads(path.read_bytes()),
                    drive_root=root,
                    drive_grants=grants,
                    **policy,
                )
            )
        )
        subprocess.run(
            [
                "go",
                "test",
                "-tags",
                "vmfixture",
                "-mod=readonly",
                "-count=1",
                "-run",
                "^TestDriveFixture$",
                ".",
            ],
            env={**os.environ, "VM_DRIVE_FIXTURE": str(self.root)},
            cwd=Path(__file__).resolve().parents[1] / "proton" / "crypto",
            timeout=120,
            check=True,
        )
        proc = subprocess.Popen([MOCK], env=self.env, stdin=subprocess.DEVNULL)
        self.addCleanup(proc.wait, timeout=5)
        self.addCleanup(proc.terminate)
        for _ in range(500):
            if self.sock.is_socket():
                return
            self.assertIsNone(proc.poll())
            time.sleep(0.01)
        self.fail("no mock owner")

    def call(self, op="drive", **args):
        with socket.socket(socket.AF_UNIX) as s:
            s.settimeout(10)
            s.connect(str(self.sock))
            s.sendall(json.dumps([TOKEN, op, args]).encode() + b"\n")
            with s.makefile("rb") as stream:
                raw = stream.readline()
                self.assertNotIn(b"PGP ", raw)
                self.assertNotIn(b"fixture-block", raw)
                self.assertNotIn(b"pass-root", raw)
                return json.loads(raw)

    def file(self, verb, path):
        return self.root / (
            "drive-" + hashlib.sha256(f"{verb} {path}".encode()).hexdigest()
        )

    def reply(self, verb, path, **value):
        file = self.file(verb, path)
        file.write_text(json.dumps(dict(Code=1000, **value)))
        file.chmod(0o600)
        return file.with_suffix(".request")

    def test_select_and_restrict(self):
        self.start(root="Folder")
        self.assertEqual(self.call("probe", service="drive"), {"ok": True})
        self.assertEqual(
            self.call(),
            {
                "items": [{"name": "Nested.txt", "collection": False, "bytes": 0}],
                "more": False,
            },
        )
        self.assertIsNone(self.call(folder=".."))
        self.assertIsNone(self.call(folder="Folder"))
        self.assertIsNone(self.call("download_file", path="sample.txt"))
        self.assertIsNone(self.call("create_folder", name="unapproved"))
        self.assertIsNone(self.call("trash_file", path="x", file_id="other"))

    def test_download_and_search(self):
        self.start("tree", "download")
        page = self.call(limit=1)
        self.assertTrue(page["more"])
        self.assertEqual(page["items"][0]["name"], "Folder")
        rows = self.call("search_files", query="TXT")["items"]
        self.assertEqual([r["path"] for r in rows], ["sample.txt", "Folder/Nested.txt"])
        reply = self.call("download_file", path="sample.txt")
        self.assertEqual(base64.b64decode(reply["base64"]), b"first second!")
        self.assertEqual(reply["sha256"], hashlib.sha256(b"first second!").hexdigest())
        rev = self.file("GET", REV)
        data = json.loads(rev.read_bytes())
        blocks = data["Revision"]["Blocks"]
        blocks[0]["BareURL"] = "https://attacker.invalid/file"
        rev.write_text(json.dumps(data))
        self.assertIsNone(self.call("download_file", path="sample.txt"))
        blocks[0]["BareURL"] = "https://cdn.proton.me/1"
        blocks[1]["Index"] = 2
        rev.write_text(json.dumps(data))
        self.assertIsNone(self.call("download_file", path="sample.txt"))

    def test_edits_and_revalidation(self):
        self.start("file_edit", "upload")
        row = self.call(query="sample")["items"][0]
        reviewed = {"file_id": row["file_id"], "path": row["name"]}
        self.assertIsNone(self.call("trash_file", path="sample.txt", file_id="old"))
        self.assertIsNone(self.call("rename_file", **reviewed, new_name="folder"))
        rename = self.reply("PUT", "/drive/shares/S/links/D/rename")
        self.assertEqual(
            self.call("rename_file", **reviewed, new_name="new.txt"), {"renamed": True}
        )
        self.assertNotIn("new.txt", rename.read_text())
        self.assertEqual(json.loads(rename.read_bytes())["OriginalHash"], "hash")
        create = self.reply("POST", "/drive/shares/S/folders", Folder={"ID": "new"})
        self.assertEqual(
            self.call("create_folder", name="New folder"), {"created": True}
        )
        self.assertNotIn("New folder", create.read_text())
        trash = self.reply(
            "POST",
            "/drive/shares/S/folders/R/trash_multiple",
            Responses=[{"ID": "D", "Response": {"Code": 1000}}],
        )
        children = self.file("GET", CHILDREN)
        raw = children.read_bytes()
        children.write_bytes(raw.replace(b'"ID":"V"', b'"ID":"X"'))
        self.assertIsNone(self.call("trash_file", **reviewed))
        self.assertFalse(trash.exists())
        children.write_bytes(raw)
        self.assertEqual(self.call("trash_file", **reviewed), {"trashed": True})
        self.assertEqual(json.loads(trash.read_bytes()), {"LinkIDs": ["D"]})

    def upload_capture(self):
        draft = self.reply(
            "POST", "/drive/shares/S/files", File={"ID": "U", "RevisionID": "A"}
        )
        self.reply(
            "GET",
            "/drive/shares/S/links/U/revisions/A/verification",
            VerificationCode="c3ludGhldGlj",
        )
        link = {"Token": "fixture-block", "BareURL": "https://cdn.proton.me/upload"}
        registration = self.reply("POST", "/drive/blocks", UploadLinks=[link])
        encrypted = self.reply("POST", link["BareURL"])
        commit = self.reply("PUT", "/drive/shares/S/files/U/revisions/A")
        return draft, link, registration, encrypted, commit

    def materialize(self, capture, folder):
        draft, link, registration, encrypted, _commit = capture
        file = json.loads(draft.read_bytes())
        file.update(
            State=1,
            Type=2,
            LinkID="U",
            FileProperties={
                "ContentKeyPacket": file["ContentKeyPacket"],
                "ActiveRevision": {"ID": "A"},
            },
        )
        self.reply("GET", CHILDREN.replace("/R/", f"/{folder}/"), Links=[file])
        block = {**link, **json.loads(registration.read_bytes())["BlockList"][0]}
        self.reply(
            "GET",
            "/drive/shares/S/files/U/revisions/A?FromBlockIndex=1&PageSize=50",
            Revision={"ID": "A", "Blocks": [block]},
        )
        copy = self.file("GET", link["BareURL"])
        copy.write_bytes(encrypted.read_bytes())
        copy.chmod(0o600)
        return copy

    def test_upload_roundtrip(self):
        self.start("upload", "download")
        capture = self.upload_capture()
        draft, _, _, encrypted, commit = capture
        self.assertIsNone(
            self.call("upload_file", path="sample.txt", content="duplicate")
        )
        self.assertIsNone(
            self.call("upload_file", path="new.txt", etag="old", content="overwrite")
        )
        self.assertEqual(
            self.call("upload_file", path="new.txt", content="synthetic file contents"),
            {"created": True},
        )
        self.assertNotIn("new.txt", draft.read_text())
        self.assertNotIn(b"synthetic file contents", encrypted.read_bytes())
        self.assertTrue(
            json.loads(commit.read_bytes())["ManifestSignature"].startswith(
                "-----BEGIN PGP SIGNATURE"
            )
        )
        copy = self.materialize(capture, "R")
        result = self.call("download_file", path="new.txt")
        self.assertEqual(base64.b64decode(result["base64"]), b"synthetic file contents")
        copy.write_bytes(b"wrong bytes")
        self.assertIsNone(self.call("download_file", path="new.txt"))

    def start_copies(self, *grants):
        self.start(
            "tree",
            "file_edit",
            "upload",
            "download",
            "shares",
            *grants,
            root="Folder",
            drive_shares={"team": "Public"},
        )
        file = self.call(query="sample.txt")["items"][0]
        return {"path": file["name"], "etag": file["etag"]}

    def test_reviewed_sharing(self):
        reviewed = self.start_copies()
        self.assertEqual(self.call("probe", service="drive"), {"ok": True})
        self.assertEqual(
            self.call("list_share_destinations"), {"destinations": ["team"]}
        )
        self.assertIsNone(self.call("list_shared_files", alias="Public"))
        self.assertIsNone(self.call("snapshot_file", **reviewed))
        capture = self.upload_capture()
        send = dict(**reviewed, alias="team", filename="report.txt")
        for changed in (
            {"filename": "../report.txt"},
            {"alias": "Public"},
            {"etag": "x" * 64},
            {"path": "Folder/sample.txt"},
        ):
            self.assertIsNone(self.call("share_file", **{**send, **changed}))
        self.assertFalse(capture[0].exists())
        self.assertEqual(
            self.call("share_file", **send),
            {"published": "report.txt", "alias": "team"},
        )
        self.assertEqual(json.loads(capture[0].read_bytes())["ParentLinkID"], "P")
        self.materialize(capture, "P")
        shared = self.call("list_shared_files", alias="team")
        self.assertEqual(len(shared["items"]), 1)
        row = shared["items"][0]
        self.assertEqual(row["name"], "report.txt")
        self.assertIsNone(self.call("share_file", **send))
        self.assertIsNone(self.call("download_file", path="Public/report.txt"))
        trash = self.reply(
            "POST",
            "/drive/shares/S/folders/P/trash_multiple",
            Responses=[{"ID": "U", "Response": {"Code": 1000}}],
        )
        tags = {"alias": "team", "filename": row["name"], "etag": row["etag"]}
        self.assertIsNone(
            self.call("unshare_file", **{**tags, "etag": reviewed["etag"]})
        )
        children = self.file("GET", CHILDREN.replace("/R/", "/P/"))
        original = children.read_bytes()
        children.write_bytes(original.replace(b'"ID": "A"', b'"ID": "X"'))
        self.assertIsNone(self.call("unshare_file", **tags))
        self.assertFalse(trash.exists())
        children.write_bytes(original)
        self.assertEqual(self.call("unshare_file", **tags), {"removed": "report.txt"})
        self.assertEqual(json.loads(trash.read_bytes()), {"LinkIDs": ["U"]})

    def test_snapshot_and_restore(self):
        reviewed = self.start_copies("tree_write")
        capture = self.upload_capture()
        self.assertEqual(
            self.call("list_file_versions", path="sample.txt"),
            {"items": [], "more": False},
        )
        self.assertIsNone(self.call("snapshot_file", path="sample.txt", etag="x" * 64))
        self.assertFalse(capture[0].exists())
        path = self.call("snapshot_file", **reviewed)["path"]
        digest = hashlib.sha256(json.dumps("sample.txt").encode()).hexdigest()
        self.assertRegex(
            path, "^VultiMail Versions/" + digest + r"-[0-9]+-[0-9a-f]{16}$"
        )
        self.assertEqual(json.loads(capture[0].read_bytes())["ParentLinkID"], "T")
        self.materialize(capture, "T")
        listing = self.call("list_file_versions", path="sample.txt")
        version = listing["items"][0]
        self.assertEqual(version["path"], path)
        self.assertFalse(version["collection"])
        self.assertEqual(self.call("list_file_versions", path="other.txt")["items"], [])
        self.assertIsNone(self.call("list_file_versions", path="other.txt", limit=51))
        restored = {
            "snapshot": path,
            "destination": "restored.txt",
            "etag": version["etag"],
        }
        for index in (0, 2, 3, 4):
            capture[index].unlink()
        for changed in (
            {"destination": "VultiMail Versions/x"},
            {"destination": "sample.txt"},
            {"snapshot": "sample.txt"},
            {"etag": reviewed["etag"]},
        ):
            self.assertIsNone(
                self.call("restore_file_version", **{**restored, **changed})
            )
        self.assertFalse(capture[0].exists())
        self.assertEqual(
            self.call("restore_file_version", **restored), {"path": "restored.txt"}
        )
        self.assertEqual(json.loads(capture[0].read_bytes())["ParentLinkID"], "F")
        self.assertEqual(self.call("list_file_versions", path="sample.txt"), listing)
        self.materialize(capture, "F")
        result = self.call("download_file", path="restored.txt")
        self.assertEqual(base64.b64decode(result["base64"]), b"first second!")
