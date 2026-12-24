"""Offline owner process for the cross-environment test. Synthetic session only."""

import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "deploy")]


def offline(event, args):
    if event in {"socket.connect", "socket.getaddrinfo", "socket.sendto"}:
        raise RuntimeError("No provider access in tests")


sys.addaudithook(offline)

from unittest.mock import patch

import protonlite_service as service
from protonlite.api import Session, write_session
from requests import Response

import lite


trash = []
filters = []


def simulate(method, url, **kwargs):
    if kwargs["allow_redirects"]:
        raise AssertionError()
    response = Response()
    response.status_code = 200
    if url.endswith("/auth/v4/refresh") and method == "POST":
        data = {"AccessToken": "new-fixture", "RefreshToken": "new-refresh"}
    elif url.endswith("/core/v4/users") and method == "GET":
        data = {"User": {"ID": "stable-owner"}}
    elif url.endswith("/core/v4/labels") and method == "GET":
        data = {"Labels": [{"Type": 3, "ID": "folder-id", "Name": "GitHub"}]
                if kwargs["params"]["Type"] == 3 else []}
    elif url.endswith("/mail/v4/filters") and method == "GET":
        data = {"Filters": filters}
    elif url.endswith("/mail/v4/filters/check") and method == "PUT":
        assert kwargs["json"]["Version"] == 2
        assert 'fileinto "GitHub";' in kwargs["json"]["Sieve"]
        data = {"Code": 1000, "Issues": []}
    elif url.endswith("/mail/v4/filters") and method == "POST":
        assert not filters and kwargs["json"]["Status"] == 1
        saved = dict(kwargs["json"], ID="private-rule", Priority=1)
        filters.append(saved)
        data = {"Code": 1000, "Filter": saved}
    elif url.endswith("/mail/v4/filters/private-rule") and method == "DELETE":
        assert filters.pop()["ID"] == "private-rule"
        data = {"Code": 1000}
    elif url.endswith("/contacts/v4/contacts") and method == "GET":
        assert kwargs["params"] == {"Page": 0, "PageSize": 500}
        data = {"Total": 28, "Contacts": [{"ID": f"private-contact-{n}"} for n in range(28)]}
    elif "/contacts/v4/contacts/private-contact-" in url and method == "GET":
        card = "BEGIN:VCARD\r\nVERSION:4.0\r\nFN:Test\r\nEND:VCARD\r\n"
        data = {"Contact": {"ID": url.rsplit("/", 1)[1], "Cards": [{"Type": 0, "Data": card}]}}
    elif url.endswith("/contacts/v4/contacts/export") and method == "GET":
        assert kwargs["params"] == {"Page": 0, "PageSize": 50}
        card = "BEGIN:VCARD\r\nVERSION:4.0\r\nUID:fixture\r\nFN:Test\r\nEND:VCARD\r\n"
        data = {"Contacts": [{"ID": "private-contact-0", "Cards": [{"Type": 2, "Data": card}]}]}
    elif url.endswith("/mail/v4/messages/delete") and method == "PUT":
        assert kwargs["json"] == {"IDs": ["private"], "CurrentLabelID": "3"}
        assert trash
        trash.clear()
        data = {"Code": 1001, "Responses": [{"Response": {"Code": 1000}}]}
    elif url.endswith("/mail/v4/messages") and kwargs["params"]["LabelID"] == "3":
        data = {"Messages": trash, "Total": len(trash)}
    elif url.endswith("/mail/v4/messages") and method == "GET":
        if kwargs["headers"]["Authorization"] == "Bearer expired-fixture":
            response.status_code = 401
            data = {}
        else:
            data = {
                "Messages": [
                    {
                        "ID": "private",
                        "LabelIDs": ["0"],
                        "Unread": 1,
                        "Subject": "Fixture",
                        "Sender": {"Address": "a@example.invalid"},
                    }
                ]
            }
    elif url.endswith("/mail/v4/messages/private") and method == "GET":
        data = {
            "Message": {
                "ID": "private",
                "LabelIDs": ["0"],
                "Sender": {"Address": "a@example.invalid"},
            }
        }
    elif url.endswith("/mail/v4/messages/label") and method == "PUT":
        assert kwargs["json"] == {"IDs": ["private"], "LabelID": "3"}
        trash.append(
            {
                "ID": "private",
                "LabelIDs": ["3"],
                "Sender": {"Address": "a@example.invalid"},
            }
        )
        data = {"Code": 1001, "Responses": [{"Response": {"Code": 1000}}]}
    else:
        raise AssertionError()
    response._content = json.dumps(data).encode()
    return response


if __name__ == "__main__":
    lite.SOCKET = Path.cwd() / "adapter.sock"
    if not Path("protonlite-recipient").exists():
        service.session_path = lambda: Path("fixture.json")
    write_session(
        Session(
            uid="owner",
            access_token="expired-fixture",
            refresh_token="old-refresh",
            salted_key_pass="fixture-pass",
        ),
        service.session_path(),
    )
    with patch("requests.Session.request", side_effect=simulate):
        service.main()
