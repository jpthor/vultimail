"""An independent, offline provider exercises the same entry point as ProtonLite."""

import asyncio
import inspect
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

from mcp.server.fastmcp.exceptions import ToolError
import providers
import simplelogin
import vultimail as vm


class Memory:
    backend = "memory"
    supported = frozenset({"mail", "probe", "calendar", "read_email", "empty_trash"})

    def __init__(self, cfg):
        self.calls = cfg["calls"]

    def dispatch(self, operation, args):
        self.calls.append((operation, args))
        if operation == "probe":
            return {"ok": True}
        if operation == "mail":
            return {"messages": [{"Subject": args.get("query", "")}]}
        if operation == "empty_trash":
            return {"eligible": 0, "preview": ""}
        raise RuntimeError("private failure detail")


class Providers(unittest.TestCase):
    def setUp(self):
        registry = patch.dict(vm.PROVIDERS, memory=Memory)
        registry.start()
        self.addCleanup(registry.stop)
        self.scope = dict(
            services=["calendar"],
            folders=["INBOX", "Trash"],
            calls=[],
            grants=["content", "send"],
        )
        self.cfg = dict(backend="memory", memory=self.scope)
        self.host = vm.configured_server(self.cfg)

    def call(self, name, **args):
        return asyncio.run(self.host.call_tool(name, args))[1]

    def test_discovery_and_routing(self):
        names = {t.name for t in asyncio.run(self.host.list_tools())}
        self.assertEqual(
            names,
            {
                "capabilities",
                "search_emails",
                "list_unread_emails",
                "wait_for_verification_email",
                "read_email",
                "list_events",
            },
        )
        caps = self.call("capabilities", check_services=True)
        self.assertEqual(caps["backend"], "memory")
        self.assertTrue(caps["read_only"])
        self.assertEqual(caps["status"]["calendar"], "connected")
        self.assertNotIn("send", caps["grants"])
        self.assertEqual(
            self.call("search_emails", query="hello")["messages"][0]["Subject"], "hello"
        )
        self.assertEqual([n for n, _ in self.scope["calls"]], ["probe", "mail"])

    def test_isolated_grants_and_sanitized_error(self):
        self.scope["grants"].append("empty_trash")
        second = vm.configured_server(self.cfg)
        self.assertNotIn("empty_trash", self.call("capabilities")["operations"])
        self.assertEqual(
            asyncio.run(second.call_tool("empty_trash", {}))[1]["eligible"], 0
        )
        with patch.object(vm, "connect") as bridge, self.assertRaises(ToolError) as err:
            self.call("read_email", message_id="abc")
        bridge.assert_not_called()
        self.assertNotIn("private failure", str(err.exception))

    def test_reject_unknown_backend_service_and_cross_provider_credentials(self):
        with self.assertRaises(vm.Refused):
            vm.configured_server({"backend": "unknown"})
        with self.assertRaises(vm.Refused):
            vm.configured_server(dict(self.cfg, protonlite={}))
        self.scope["services"].append("drive")
        with self.assertRaises(ValueError):
            vm.configured_server(self.cfg)

    def test_negative_probe_and_metadata_only_scope(self):
        self.scope["grants"] = []
        self.host = vm.configured_server(self.cfg)
        with patch.object(Memory, "dispatch", return_value={"ok": False}) as dispatch:
            caps = self.call("capabilities", check_services=True)
            self.assertEqual(caps["status"]["calendar"], "unavailable")
            with self.assertRaises(ToolError):
                self.call("search_emails", query="text", full_text=True)
            dispatch.assert_called_once_with("probe", {"service": "calendar"})

    def test_bundled_contract(self):
        (wheel,) = (Path(__file__).resolve().parents[1] / "vendor").glob(
            "protonlite-*.whl"
        )
        with patch.object(sys, "path", [str(wheel), *sys.path]):
            from protonlite_provider import (
                management,
                provider,
                scope,
                simplelogin as sl,
            )
        self.assertEqual(provider.ProtonProvider.supported, providers.OPERATIONS)
        self.assertEqual(scope.TOOLS, providers.TOOLS)
        self.assertEqual(scope.GRANTS, providers.GRANTS)
        self.assertEqual(tuple(scope.LABELS), vm.lite.LABELS)
        self.assertEqual(management.TOOLS, providers.native.TOOLS)
        self.assertEqual(sl.TOOLS, simplelogin.TOOLS)
        for tools, schema, implementation in (
            (sl.TOOLS, simplelogin.AliasTools, sl.API),
            (management.TOOLS, providers.native.Native, management.Native),
        ):
            for name in tools:
                with self.subTest(name=name):

                    def signature(cls):
                        return inspect.signature(getattr(cls, name), eval_str=True)

                    self.assertEqual(signature(schema), signature(implementation))
