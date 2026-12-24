"""Socket activation test client and synthetic adapters for blood_systemd.sh."""

import json
import os
import socket
import struct
import sys
from contextlib import ExitStack
from pathlib import Path

TOKEN = "a" * 64
ALIAS_TOKEN = "b" * 64
FIXTURE_UID = 65534


def send(stream, data):
    stream.write(json.dumps(data).encode() + b"\n")
    stream.flush()


def receive(stream):
    line = stream.readline()
    assert line.endswith(b"\n"), "Worker closed the session before replying"
    assert TOKEN.encode() not in line and ALIAS_TOKEN.encode() not in line
    return json.loads(line)["result"]


def request(stream, method, **params):
    send(stream, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})


def open_session(work, stack, grants):
    cfg = {
        "backend": "protonlite",
        "protonlite": {
            "uid": FIXTURE_UID,
            "token": TOKEN,
            "services": ["contacts"],
            "grants": grants,
        },
        "simplelogin": {"token": ALIAS_TOKEN, "write": True},
    }
    staged = work / "next"
    staged.write_text(json.dumps(cfg))
    staged.chmod(0o600)
    staged.replace(work / "config.json")
    client = stack.enter_context(socket.socket(socket.AF_UNIX))
    client.settimeout(30)
    client.connect(str(work / "listener"))
    stream = stack.enter_context(client.makefile("rwb"))
    request(
        stream,
        "initialize",
        protocolVersion="2025-11-25",
        capabilities={},
        clientInfo={"name": "fixture", "version": "1"},
    )
    assert receive(stream)["serverInfo"]["name"] == "VultiMail"
    send(stream, {"jsonrpc": "2.0", "method": "notifications/initialized"})
    return stream


def listen(work, stack, name):
    listener = stack.enter_context(socket.socket(socket.AF_UNIX))
    listener.settimeout(30)
    path = work / "lib" / f"vultimail-{name}" / "adapter.sock"
    listener.bind(str(path))
    path.chmod(0o666)
    listener.listen()
    return listener


def respond(listener, expected, result):
    with listener.accept()[0] as client, client.makefile("rwb") as stream:
        client.settimeout(10)
        pid, uid, _ = struct.unpack(
            "3i", client.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, 12)
        )
        assert uid not in (0, FIXTURE_UID), "Expected an isolated DynamicUser"
        assert json.loads(stream.readline()) == expected, "Unexpected adapter request"
        send(stream, result)
        return pid


def main(work):
    with ExitStack() as stack:
        # Each Accept=yes instance must retain its own LoadCredential snapshot.
        first = open_session(work, stack, [])
        second = open_session(work, stack, ["content"])
        for stream, armed in ((second, True), (first, False)):
            request(stream, "tools/list")
            names = {tool["name"] for tool in receive(stream)["tools"]}
            assert {"list_unread_emails", "simplelogin_stats", "list_contacts"} <= names
            assert ("read_email" in names) == armed
            assert ("create_random_alias" in names) == armed
            assert "send_email" not in names
        request(first, "tools/call", name="read_email", arguments={"message_id": "x"})
        assert receive(first)["isError"] is True

        # Bind the synthetic owner sockets as an unprivileged peer. Both are
        # visible to the services through the fixture-only /var/lib mount.
        os.setgroups([])
        os.setgid(FIXTURE_UID)
        os.setuid(FIXTURE_UID)
        proton = listen(work, stack, "protonlite")
        aliases = listen(work, stack, "simplelogin")
        request(
            first, "tools/call", name="capabilities", arguments={"check_services": True}
        )
        pid = respond(proton, [TOKEN, "probe", {"service": "contacts"}], {"ok": True})
        assert (
            respond(
                aliases,
                {"token": ALIAS_TOKEN, "name": "simplelogin_stats", "args": {}},
                {"count": 1},
            )
            == pid
        )
        caps = receive(first)["structuredContent"]
        assert caps["read_only"] is True
        assert caps["status"] == {
            "contacts": "connected",
            "simplelogin": "connected",
            "calendar": "disabled",
            "drive": "disabled",
        }
        request(second, "tools/call", name="list_unread_emails", arguments={})
        assert (
            respond(
                proton,
                [TOKEN, "mail", {"folder": "INBOX", "limit": 10, "unread": True}],
                {"messages": [{"Subject": "synthetic"}]},
            )
            != pid
        )
        assert receive(second)["structuredContent"]["messages"] == [
            {"Subject": "synthetic"}
        ]
    print(
        "PASS systemd Blood socket activation, credentials, isolation, grants and both adapters"
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
