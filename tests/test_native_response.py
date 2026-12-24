"""Exercise the request driver with synthetic HTTP responses only."""

import unittest
from unittest.mock import Mock, patch

try:
    from protonlite import _blood, api
except ImportError:
    _blood = None


@unittest.skipUnless(_blood and _blood.available(), "requires staged SDK")
class ResponseTests(unittest.TestCase):
    def exercise(
        self,
        native,
        status,
        code,
        method="GET",
        path="/messages",
        delay="5",
        batch=False,
    ):
        client = api.ProtonAPI()
        client.session.refresh_token = "synthetic"
        client.refresh = Mock()
        response = Mock(
            text="synthetic",
            status_code=status,
            ok=status < 400,
            headers={"Retry-After": delay},
        )
        response.json.return_value = {"Code": code}
        with (
            patch.object(_blood, "available", return_value=native),
            patch.object(client._http, "request", return_value=response) as http,
            patch.object(api.time, "sleep") as sleep,
        ):
            try:
                result = client.request(method, path, accept_multiple=batch)
            except api.ProtonError as exc:
                result = type(exc).__name__
        return result, http.call_count, client.refresh.call_count, sleep.call_count

    def test_response_parity(self):
        for status, code in [
            (200, None),
            (200, 1000),
            (200, 1001),
            (400, 8002),
            (401, 9001),
            (403, 12087),
            (401, 10013),
            (403, 10013),
            (401, 0),
            (429, 0),
            (500, 0),
        ]:
            for method in ("GET", "POST", "DELETE", "PUT"):
                with self.subTest(status=status, code=code, method=method):
                    expected = self.exercise(False, status, code, method)
                    self.assertEqual(
                        self.exercise(True, status, code, method), expected
                    )
                    if method != "GET":
                        self.assertEqual(expected[1:], (1, 0, 0))

    def test_throttle_limits(self):
        for path, delay in [
            ("/contacts/v4/contacts", "1"),
            ("/contacts/v4/contacts/export", "3"),
            ("/messages", "31"),
            ("/messages", "invalid"),
        ]:
            self.assertEqual(
                self.exercise(True, 429, 0, path=path, delay=delay)[1:], (1, 0, 0)
            )
        self.assertEqual(self.exercise(True, 429, 0, delay="30")[1:], (2, 0, 1))
        self.assertEqual(self.exercise(True, 200, 1001, batch=True)[0], {"Code": 1001})

    def test_storage(self):
        from protonlite import drive

        with patch.object(_blood, "call", wraps=_blood.call) as trace:
            url = "https://files.proton.me:443/data?foo=private"
            self.assertEqual(drive._block_url(url), url)
            self.assertNotIn("private", repr(trace.call_args_list))
        for bad in (
            "http://files.proton.me",
            "https://x.proton.me:123",
            "https://foo@a.proton.me",
            "https://.proton.me",
        ):
            with self.assertRaises(api.ProtonError):
                drive._block_url(bad)
        self.assertEqual(_blood.call("drive.order", start=11, indices=[12, 11]), [1, 0])
        for bad in ([1, 1], [2], [1, 3], [True], list(range(1, 52))):
            with self.assertRaises(ValueError):
                _blood.call("drive.order", start=1, indices=bad)
