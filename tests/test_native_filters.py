"""Offline differential checks for the in-tree Blood filter implementation."""

import re
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

try:
    from protonlite import _blood
except (ModuleNotFoundError, ImportError):
    _blood = None


@unittest.skipUnless(_blood and _blood.available(), "build the native owner SDK first")
class NativeFilters(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from protonlite_provider import filing, filters

        cls.filing = filing
        cls.filters = filters

    def compare(self, function, *args):
        with (
            patch.object(self.filters, "available", return_value=False),
            patch.object(self.filing, "available", return_value=False),
        ):
            try:
                expected = function(*args)
            except (TypeError, ValueError):
                expected = ValueError
        if expected is ValueError:
            with self.assertRaises((ValueError, TypeError)):
                function(*args)
        else:
            self.assertEqual(function(*args), expected)

    def test_conditions_and_literals(self):
        for value in [
            "",
            "a",
            'quote " and slash \\',
            "x" * 254,
            "x" * 255,
            "雪" * 254,
            "A\u200b",
            "\t",
            "line\nbreak",
            "x\x00",
            "x\u00a0y",
            "a\u0301",
            "${1}",
            "x\u2028y",
            "outer ",
            " inner",
            "x\ue000",
            "x\u007f",
        ]:
            with self.subTest(value=value):
                self.compare(self.filters.literal, value, 254)
                self.compare(self.filters.condition, "subject", value)
        for field in ["sender", "recipient", "domain", "invalid"]:
            for value in [
                "a@EXAMPLE.org",
                "a+b@x.y",
                "*@example.org",
                "github.com",
                "a@a@b.c",
                "@a.c",
                "a@incomplete",
                "a@a..b",
                "a@-bad.org",
                "a@a.b-",
                "a@" + "x" * 64 + ".org",
                "a" * 65 + "@x.y",
            ]:
                with self.subTest(field=field, value=value):
                    self.compare(self.filters.condition, field, value)

    def test_reviewed_script_equal_to_python(self):
        native = Mock(policy={"user_id": "fixture"}, previews={})
        native.client.api.get.return_value = {"Filters": []}
        native.labels.return_value = {'Folders/Team "A"': "folder"}
        for field, value in [
            ("subject", 'review \\ "quoted" ☃'),
            ("domain", "*@example.org"),
            ("sender", "sender@example.org"),
            ("recipient", "a+b@x.y"),
        ]:
            rule = ("Test", field, value, 'Folders/Team "A"', False)
            with patch.object(self.filters, "available", return_value=False):
                previous = self.filters.change(native, "", "", rule)["after"]
            preview = self.filters.change(native, "", "", rule)
            self.assertTrue(preview["requires_confirmation"])
            self.assertEqual(preview["after"], previous)
            compiled = _blood.call(
                "filter_rule",
                name=rule[0],
                field=field,
                value=value,
                destination=rule[3],
                enabled=False,
            )
            self.assertEqual(
                compiled["payload"],
                {"Name": "Test", "Version": 2, "Status": 0, "Sieve": previous["sieve"]},
            )
        native.client.api.post.assert_not_called()
        native.client.api.put.assert_not_called()
        native.client.api.delete.assert_not_called()

    def test_inventory_and_destination(self):
        native = Mock()
        native.labels.return_value = {
            "Labels/STRASSE": "1",
            "Folders/Straße": "2",
            "Labels/Unique": "3",
        }
        for path in [
            "Labels/Unique",
            "Labels/unique",
            "Folders/Straße",
            "Labels/Missing",
            "Labels/Inbox",
            "Folders/nested/name",
            "Labels/STRASSE",
        ]:
            self.compare(self.filters.destination_id, native, path)
        row = {"ID": "abc_-1", "Priority": 2, "Name": "name", "Status": 1}
        rows = [row, dict(row, ID="z", Priority=-1), dict(row, ID="a")]
        native.client.api.get.return_value = {"Filters": rows}
        self.assertEqual(list(self.filters.inventory(native)), ["z", "abc_-1", "a"])
        for broken in [
            [row, row],
            [dict(row, Priority=False)],
            [dict(row, Status=True)],
            [dict(row, ID="Order")],
            [dict(row, ID="x/y")],
            [dict(row, Name=0)],
        ]:
            native.client.api.get.return_value = {"Filters": broken}
            self.compare(self.filters.inventory, native)

    def test_visible_header_matching_and_overlap(self):
        person = SimpleNamespace(address="User@Example.org")
        row = SimpleNamespace(
            sender=person, subject="Eine Straße", to=[], cc=[], bcc=[person]
        )
        for field, value in [
            ("domain", "*@example.org"),
            ("domain", "org"),
            ("recipient", "user@example.org"),
            ("sender", "not@example.org"),
            ("subject", "STRASSE"),
            ("subject", "absent"),
        ]:
            self.compare(self.filing.matches, row, field, value)
        for script in [
            "if xxx { STOP ; }",
            "nonstop; _stop; stoped;",
            "ſtop\n;",
            "stop;",
            "",
        ]:
            info = _blood.call("filter_overlap", test="XXX", script=script)
            self.assertEqual(
                info["may_stop"], bool(re.search(r"(?i)\bstop\s*;", script))
            )
            self.assertEqual(
                info["same_condition_possible"], "xxx" in script.casefold()
            )
