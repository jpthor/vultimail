"""Synthetic checks at the owner policy boundary of the staged SDK."""

import unittest
from types import SimpleNamespace
from unittest.mock import patch

try:
    from protonlite import _blood
except ImportError:
    _blood = None


@unittest.skipUnless(
    _blood and _blood.available(), "build the in-tree ProtonLite library"
)
class NativeProvider(unittest.TestCase):
    def test_scope_with_each_permission_missing(self):
        from protonlite_provider import scope

        full = {
            "grants": list(scope.GRANTS),
            "folders": list(scope.LABELS),
            "services": ["contacts", "drive", "calendar"],
        }
        variants = [full, {"grants": [], "folders": [], "services": []}]
        for key, values in full.items():
            variants.extend(
                {**full, key: [v for v in values if v != missing]} for missing in values
            )
        for cfg in variants:
            with patch.object(_blood, "available", return_value=False):
                expected = {name: scope.enabled(cfg, name) for name in scope.TOOLS}
            self.assertEqual(
                {name: scope.enabled(cfg, name) for name in scope.TOOLS}, expected, cfg
            )

    def test_approval_consumption_with_real_host_state(self):
        from protonlite_provider import review

        for change in ("none", "owner", "payload", "state", "token", "expired"):
            with (
                self.subTest(change=change),
                patch.object(review.time, "monotonic") as now,
            ):
                host = SimpleNamespace(policy={"user_id": "fixture"}, previews={})
                now.return_value = 0
                token = review.check(host, "edit", "", {"n": 1}, 1)["confirmation"]
                if change == "owner":
                    host.policy["user_id"] = "other"
                if change == "expired":
                    now.return_value = review.TTL
                if change == "none":
                    self.assertIsNone(review.check(host, "edit", token, {"n": 1}, 1))
                else:
                    with self.assertRaises(PermissionError):
                        review.check(
                            host,
                            "edit",
                            "wrong" if change == "token" else token,
                            {"n": 2 if change == "payload" else 1},
                            2 if change == "state" else 1,
                        )
                self.assertFalse(host.previews)
                host.policy["user_id"] = "fixture"
                with self.assertRaises(PermissionError):
                    review.check(host, "edit", token, {"n": 1}, 1)

    def test_bounds_and_types(self):
        for key, bad in [
            ("limit", [True, 1.0, 0, 51, "1", None]),
            ("offset", [False, -1, 100001, 1.5]),
            ("query", [None, [], "☃" * 161]),
        ]:
            args = {"limit": 50, "offset": 100000, "query": "☃" * 160}
            self.assertTrue(_blood.call("provider.list", **args))
            for value in bad:
                self.assertFalse(
                    _blood.call("provider.list", **{**args, key: value}), (key, value)
                )
        with self.assertRaises(ValueError):
            _blood.call("unknown")
