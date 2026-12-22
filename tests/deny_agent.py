#!/usr/bin/env python3
"""Vulti MCP stand-in for isolated CI. Never provides a credential."""

import json
from pathlib import Path
import sys

assert sys.argv[1:] == ["mcp"]
for line in sys.stdin:
    request = json.loads(line)
    if "id" not in request:
        continue
    if request["method"] == "initialize":
        result = dict(
            protocolVersion="2025-06-18",
            serverInfo=dict(name="vulti-agent", version="0.1.22"),
            capabilities={"tools": {}},
        )
    elif request["method"] == "tools/list":
        result = dict(tools=[dict(name="vulti_get", inputSchema={"type": "object"})])
    else:
        assert request["method"] == "tools/call"
        assert request["params"]["name"] == "vulti_get"
        if request["params"]["arguments"] == {"id": "alias-fixture"}:
            Path("/home/box/alias-called").touch()
        else:
            assert request["params"]["arguments"] == {"id": "fixture"}
            Path("/home/box/vulti-called").touch()
        result = dict(
            isError=True, content=[dict(type="text", text="synthetic-private-error")]
        )
    print(json.dumps(dict(jsonrpc="2.0", id=request["id"], result=result)), flush=True)
