"""FRITZ!OS 7.x USB-Fernanschluss web UI fallback."""
import json
import os
import sys
import unittest
import urllib.error
import urllib.parse
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "aura_bridge"))
from fritz_web import FritzWeb  # noqa: E402


class FritzWebAura(unittest.TestCase):
    def setUp(self):
        self.web = FritzWeb("192.0.2.1", "test", "test")
        self.web.sid = "0123456789abcdef"
        self.fields = {"enabled": "1", "aura4other": "1", "aura4printer": "0", "aura4storage": "1"}

    @staticmethod
    def http_error(code):
        return urllib.error.HTTPError("http://192.0.2.1/api/v0/generic/aura", code, "", {}, None)

    def test_rest_backend_unchanged(self):
        with mock.patch.object(self.web, "api", side_effect=[self.fields, None]) as api, \
                mock.patch.object(self.web, "_legacy_aura") as legacy:
            self.assertEqual(self.web.get_aura(), self.fields)
            self.web.set_aura(enabled=0)
        api.assert_has_calls([
            mock.call("GET", "generic/aura"),
            mock.call("PUT", "generic/aura", {"enabled": "0"}),
        ])
        legacy.assert_not_called()

    def test_fallback_only_for_unsupported_endpoint(self):
        for code in (400, 404):
            with self.subTest(code=code):
                self.web._aura_backend = None
                with mock.patch.object(self.web, "api", side_effect=self.http_error(code)) as api, \
                        mock.patch.object(self.web, "_legacy_aura", return_value=self.fields):
                    self.assertEqual(self.web.get_aura(), self.fields)
                    self.assertEqual(self.web.get_aura(), self.fields)
                api.assert_called_once_with("GET", "generic/aura")

        for code in (401, 403, 500):
            with self.subTest(code=code):
                self.web._aura_backend = None
                with mock.patch.object(self.web, "api", side_effect=self.http_error(code)), \
                        mock.patch.object(self.web, "_legacy_aura") as legacy:
                    with self.assertRaises(urllib.error.HTTPError):
                        self.web.get_aura()
                legacy.assert_not_called()

    def test_login_failure_is_not_an_endpoint_failure(self):
        self.web.sid = None
        with mock.patch.object(self.web, "login", side_effect=self.http_error(400)), \
                mock.patch.object(self.web, "_legacy_aura") as legacy:
            with self.assertRaises(urllib.error.HTTPError):
                self.web.get_aura()
        legacy.assert_not_called()

    def response(self, state, apply=False):
        data = {"usbRemote": {name: state[key] for key, name in self.web.LEGACY_AURA_FIELDS.items()}}
        if apply:
            data["apply"] = "ok"
        return self.json_response({"pid": "usbRemo", "data": data})

    @staticmethod
    def json_response(data):
        response = mock.MagicMock()
        response.__enter__.return_value.read.return_value = json.dumps(data).encode()
        return response

    def test_legacy_roundtrip_preserves_printer_storage_and_other_flags(self):
        off = dict(self.fields, enabled="0")
        with mock.patch.object(self.web, "api", side_effect=self.http_error(400)), \
                mock.patch("fritz_web.urllib.request.urlopen", side_effect=[
                    self.response(self.fields), self.response(self.fields), self.response(off, apply=True),
                    self.response(off), self.response(self.fields, apply=True),
                ]) as urlopen:
            self.assertEqual(self.web.get_aura(), self.fields)
            self.assertEqual(self.web.set_aura(enabled=0), off)
            self.assertEqual(self.web.set_aura(enabled=1), self.fields)
        requests = urlopen.call_args_list
        read = {"page": ["usbRemo"], "sid": [self.web.sid], "sidRenew": ["true"]}
        for call in requests:
            self.assertEqual(call.args[0], "http://192.0.2.1/data.lua")
        for idx in (0, 1, 3):
            self.assertEqual(urllib.parse.parse_qs(requests[idx].kwargs["data"].decode()), read)
        for idx, state in ((2, off), (4, self.fields)):
            expected = dict(read, apply=[""])
            expected.update({name: [state[key]] for key, name in self.web.LEGACY_AURA_FIELDS.items()})
            self.assertEqual(urllib.parse.parse_qs(requests[idx].kwargs["data"].decode(),
                                                   keep_blank_values=True), expected)

    def test_legacy_incomplete_response_does_not_write(self):
        with mock.patch.object(self.web, "api", side_effect=self.http_error(400)), \
                mock.patch("fritz_web.urllib.request.urlopen",
                           return_value=self.json_response({"data": {"usbRemote": {"isRemoteEnabled": "1"}}})) as urlopen:
            with self.assertRaisesRegex(RuntimeError, "missing settings"):
                self.web.set_aura(enabled=0)
        self.assertEqual(urlopen.call_count, 1)
        self.assertNotIn("apply", urllib.parse.parse_qs(urlopen.call_args.kwargs["data"].decode()))

    def test_legacy_apply_must_succeed(self):
        self.web._aura_backend = "legacy"
        with mock.patch("fritz_web.urllib.request.urlopen", side_effect=[
            self.response(self.fields), self.response(self.fields),
        ]):
            with self.assertRaisesRegex(RuntimeError, "not applied"):
                self.web.set_aura(enabled=0)

    def test_legacy_apply_must_return_requested_state(self):
        self.web._aura_backend = "legacy"
        with mock.patch("fritz_web.urllib.request.urlopen", side_effect=[
            self.response(self.fields), self.response(self.fields, apply=True),
        ]):
            with self.assertRaisesRegex(RuntimeError, "do not match"):
                self.web.set_aura(enabled=0)


if __name__ == "__main__":
    unittest.main()
