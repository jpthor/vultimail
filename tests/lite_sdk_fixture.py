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


def simulate(method, url, **kwargs):
    if kwargs["allow_redirects"]:
        raise AssertionError()
    response = Response()
    response.status_code = 200
    if url.endswith("/auth/v4/refresh") and method == "POST":
        data = {"AccessToken": "new-fixture", "RefreshToken": "new-refresh"}
    elif url.endswith("/core/v4/users") and method == "GET":
        data = {"User": {"ID": "stable-owner"}}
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
    write_session(
        Session(
            uid="owner",
            access_token="expired-fixture",
            refresh_token="old-refresh",
            salted_key_pass="fixture-pass",
        ),
        service.SESSION,
    )
    marker = Path("protonlite-recipient")
    if marker.exists():
        service.protect(marker.read_text())
    else:
        service.session_path = lambda: service.SESSION
    with patch("requests.Session.request", side_effect=simulate):
        service.main()
