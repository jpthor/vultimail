import asyncio
import unittest
from unittest.mock import MagicMock, call, patch

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.exceptions import ToolError

import vultimail as vm


class Cleanup(unittest.TestCase):
    def setUp(self):
        self.cfg = {
            "username": "test", "sha256": "0" * 64,
            "folders": ["INBOX", "Archive", "Trash", "Spam"],
            "mail_actions": ["organize", "empty_trash", "empty_spam"],
        }
        self.host = FastMCP("cleanup")
        vm.register_mail(self.host, self.cfg)
        self.client = MagicMock()
        self.client.select.return_value = ("OK", [b"2"])
        self.client.response.return_value = ("UIDVALIDITY", [b"34"])
        self.client.capability.return_value = ("OK", [b"IMAP4rev1 MOVE UIDPLUS"])
        self.client._quote.side_effect = lambda folder: f'"{folder}"'
        self.ids = [1, 7]
        self.client.uid.side_effect = self.uid
        for mock in (patch.object(vm, "settings", return_value=self.cfg),
                     patch.object(vm, "connect")):
            obj = mock.start()
            self.addCleanup(mock.stop)
        obj.return_value.__enter__.return_value = self.client

    def uid(self, op, target, *args):
        if op == "SEARCH":
            return "OK", [" ".join(map(str, self.ids)).encode()]
        if op == "FETCH":
            name = "alice" if target == "1" else "bob"
            return "OK", [(b"header", f"From: {name}@example.org\r\n\r\n".encode())]
        if op == "EXPUNGE":
            for uid in target.split(","):
                self.ids.remove(int(uid))
        return "OK", [None]

    def invoke(self, tool, **kwargs):
        return asyncio.run(self.host.call_tool(tool, kwargs))[1]

    def test_moves(self):
        for tool, dest in (("archive_email", "Archive"), ("delete_email", "Trash"),
                           ("move_to_spam", "Spam")):
            self.assertTrue(self.invoke(tool, message_id="34:7")["accepted"])
            self.client.uid.assert_called_with("MOVE", "7", f'"{dest}"')
        self.assertFalse(any(c.args[0] in ("EXPUNGE", "STORE")
                             for c in self.client.uid.call_args_list))

    def test_move_denials(self):
        self.cfg["blocked_senders"] = ["alice@example.org"]
        for kwargs in ({"message_id": "13:7"}, {"message_id": "34:1"},
                       {"message_id": "34:7", "folder": "Trash"}):
            with self.assertRaises(ToolError):
                self.invoke("delete_email", **kwargs)
        self.cfg["folders"].remove("Trash")
        with self.assertRaises(ToolError):
            self.invoke("delete_email", message_id="34:7")
        self.client.capability.return_value = ("OK", [b"IMAP4rev1"])
        with self.assertRaises(ToolError):
            self.invoke("move_to_spam", message_id="34:7")
        self.assertTrue(all(c.args[0] == "FETCH" for c in self.client.uid.call_args_list))

    def test_preview_bound_to_folder_generation_and_contents(self):
        preview = self.invoke("empty_trash")
        self.client.select.assert_called_with('"Trash"', readonly=True)
        self.assertEqual(preview["eligible"], 2)
        token = preview["preview"]
        with self.assertRaises(ToolError):
            self.invoke("empty_spam", confirmation=token)
        self.ids.append(10)
        with self.assertRaises(ToolError):
            self.invoke("empty_trash", confirmation=token)
        self.ids.pop()
        self.client.response.return_value = ("UIDVALIDITY", [b"35"])
        with self.assertRaises(ToolError):
            self.invoke("empty_trash", confirmation=token)
        self.assertTrue(all(c.args[0] == "SEARCH" for c in self.client.uid.call_args_list))

    def test_filtered_cleanup(self):
        self.cfg["mail_actions"] = ["empty_spam"]
        self.cfg["blocked_senders"] = ["alice@example.org"]
        preview = self.invoke("empty_spam")
        self.assertEqual(preview["eligible"], 1)
        result = self.invoke("empty_spam", confirmation=preview["preview"])
        self.client.select.assert_called_with('"Spam"', readonly=False)
        self.client.uid.assert_has_calls([
            call("STORE", "7", "+FLAGS.SILENT", r"(\Deleted)"), call("EXPUNGE", "7")
        ])
        self.assertEqual((result["removed"], self.ids), (1, [1]))
        self.client.expunge.assert_not_called()
        self.client.close.assert_not_called()
        with self.assertRaises(ToolError):
            self.invoke("empty_trash")

    def test_batches_and_empty(self):
        self.ids = list(range(1, 252))
        preview = self.invoke("empty_trash")
        result = self.invoke("empty_trash", confirmation=preview["preview"])
        self.assertEqual(result["removed"], 251)
        self.assertEqual(result["remaining"], 0)
        self.assertEqual(self.invoke("empty_trash")["preview"], "")
        self.assertEqual(sum(c.args[0] == "EXPUNGE" for c in self.client.uid.call_args_list), 2)

    def test_permissions_and_missing_uidplus(self):
        for actions in ([], ["organize"]):
            host = FastMCP("test")
            vm.register_mail(host, {**self.cfg, "mail_actions": actions})
            names = {tool.name for tool in asyncio.run(host.list_tools())}
            self.assertFalse(names & {"empty_trash", "empty_spam"})
            self.assertEqual("delete_email" in names, bool(actions))
        self.client.capability.return_value = ("OK", [b"IMAP4rev1"])
        with self.assertRaises(ToolError):
            self.invoke("empty_trash", confirmation="bad")
        self.client.uid.assert_not_called()

    def test_failed_batch_stops_cleanup(self):
        for failure in ("STORE", "EXPUNGE"):
            self.ids = list(range(1, 260))
            self.client.uid.reset_mock()

            def reject(op, *args):
                if op == failure:
                    return "NO", [b"private server details"]
                return self.uid(op, *args)

            self.client.uid.side_effect = reject
            preview = self.invoke("empty_trash")
            with self.assertRaises(ToolError) as caught:
                self.invoke("empty_trash", confirmation=preview["preview"])
            self.assertNotIn("private server details", str(caught.exception))
            ops = [c.args[0] for c in self.client.uid.call_args_list]
            self.assertEqual(ops[-1], failure)
            self.assertEqual(ops.count("STORE"), 1)
            self.assertEqual(ops.count("EXPUNGE"), int(failure == "EXPUNGE"))
