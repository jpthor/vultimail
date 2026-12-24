"""Isolated, synthetic Python baselines. No configured accounts or sessions."""

import json
import socket
import sys
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parents[1]
(WHEEL,) = (ROOT / "vendor").glob("protonlite-*.whl")
sys.path[:0] = [str(WHEEL), str(ROOT)]


def mail(path, source=None):
    from deploy import protonlite_service as service

    row = SimpleNamespace(
        id="m1",
        sender=SimpleNamespace(address="fixture@example.invalid"),
        subject="Synthetic message",
        time=1735689600,
        unread=True,
        labels=["0"],
    )
    policy = {"grants": [], "services": [], "folders": ["INBOX"], "blocked_senders": []}
    client = SimpleNamespace(list_messages=lambda **kwargs: [row])
    if source == "fixture-api":
        from protonlite import ProtonMail
        from protonlite.api import DEFAULT_HOST, ProtonAPI, Session

        def fixture_api(method, url, **kwargs):
            if (
                method != "GET"
                or url != DEFAULT_HOST + "/mail/v4/messages"
                or kwargs["headers"].get("Authorization") != "Bearer fixture-access"
                or kwargs["headers"].get("x-pm-uid") != "fixture-uid"
            ):
                raise ValueError("unsupported fixture route")
            return SimpleNamespace(
                status_code=200,
                ok=True,
                json=lambda: json.loads(Path("messages.json").read_bytes()),
            )

        api = ProtonAPI(
            session=Session(uid="fixture-uid", access_token="fixture-access")
        )
        api._http = SimpleNamespace(request=fixture_api)
        client = ProtonMail(api)
    with service.Server(path, service.Handler) as server:
        server.token = "a" * 64
        server.reader = service.ProtonProvider(client, policy)
        server.serve_forever()


def sdk():
    from protonlite import calendar, contacts
    from protonlite_provider import provider

    ops = {
        "contacts.parse_vcard": contacts.parse_vcard,
        "calendar._fold": calendar._fold,
        "provider.text": provider.text,
    }
    for line in sys.stdin.buffer:
        req = json.loads(line)
        value = ops[req["op"]](**req["args"])
        print(json.dumps(value, ensure_ascii=False, separators=(",", ":")), flush=True)


def dav():
    import sqlite3

    from waitress import create_server

    import vultimail_dav as gateway

    def fake(name, **kwargs):
        if "device" in data:
            if name == "list_contact_records":
                name = "contacts"
                kwargs["records"] = True
            elif name != "read_contact":
                raise AssertionError(name)
            with socket.socket(socket.AF_UNIX) as client:
                client.settimeout(5)
                client.connect("socket")
                client.sendall(json.dumps(["a" * 64, name, kwargs]).encode() + b"\n")
                with client.makefile("rb") as reply:
                    return json.loads(reply.readline())
        if name == "list_contact_records":
            return {"items": [{"contact_id": "c1"}], "total": 1, "more": False}
        if name == "list_events":
            return {"items": [{"event_id": "e1"}], "more": False}
        if name in ("read_contact", "read_event"):
            path = kwargs["path"]
            body = data[path]
            return {"content": body, "path": path, "etag": gateway.digest(body)}
        raise AssertionError(name)

    data = json.loads(sys.stdin.readline())
    devices = SimpleNamespace(
        managed=False,
        match=lambda secret, user: (
            (user, secret) == ("vulti", data.get("device", "fixture-all"))
        ),
    )
    db = sqlite3.connect(":memory:", check_same_thread=False)
    app = gateway.application(fake, db, ["default"], devices, False, background=False)
    server = create_server(app, host="127.0.0.1", port=0, threads=1)
    print(server.effective_port, flush=True)
    server.run()


if __name__ == "__main__":
    {"sdk": sdk, "mail": mail, "dav": dav}[sys.argv[1]](*sys.argv[2:])
