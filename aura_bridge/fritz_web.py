#!/usr/bin/env python3
"""FRITZ!OS web interface helper: login (login_sid.lua v2, PBKDF2) and the USB-Fernanschluss
setting at /api/v0/generic/aura, with a fallback to the legacy /data.lua usbRemo page
(fields: enabled, aura4other, aura4printer, aura4storage, status when available).

restart_aura() switches USB-Fernanschluss off and on, which makes the box stop and restart its
AURA service. That is the recovery for a hung service (see docs/PROTOCOL.md, "Box quirks").

usage:
  fritz_web.py [--box IP] [--cred FILE|-] get
  fritz_web.py [--box IP] [--cred FILE|-] restart
"""
import argparse
import hashlib
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from aura_soap import Aura, load_cred  # noqa: E402


def pbkdf2_sha256(password, salt, iterations, dklen=32):
    """PBKDF2-HMAC-SHA256. HAOS's Python has no hashlib.pbkdf2_hmac, so fall back to pure Python."""
    if hasattr(hashlib, "pbkdf2_hmac"):
        return hashlib.pbkdf2_hmac("sha256", password, salt, iterations, dklen)
    if len(password) > 64:
        password = hashlib.sha256(password).digest()
    password = password.ljust(64, b"\0")
    inner = hashlib.sha256(bytes(b ^ 0x36 for b in password))
    outer = hashlib.sha256(bytes(b ^ 0x5C for b in password))

    def prf(msg):
        i = inner.copy()
        i.update(msg)
        o = outer.copy()
        o.update(i.digest())
        return o.digest()

    out, block = b"", 1
    while len(out) < dklen:
        u = prf(salt + block.to_bytes(4, "big"))
        acc = int.from_bytes(u, "big")
        for _ in range(iterations - 1):
            u = prf(u)
            acc ^= int.from_bytes(u, "big")
        out += acc.to_bytes(32, "big")
        block += 1
    return out[:dklen]


class FritzWeb:
    # FRITZ!OS 7.x exposes the USB settings through the older web UI form.
    # Web recovery requires PBKDF2 login, available since FRITZ!OS 7.24.
    LEGACY_AURA_FIELDS = {
        "enabled": "isRemoteEnabled",
        "aura4other": "isOtherRemoteEnabled",
        "aura4printer": "isPrinterRemoteEnabled",
        "aura4storage": "isStorageRemoteEnabled",
    }

    def __init__(self, box, user, password, timeout=15):
        self.base = f"http://{box}"
        self.user, self.password = user, password
        self.timeout = timeout
        self.sid = None
        self._aura_backend = None

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=self.timeout) as r:
            return r.read().decode("utf-8", "replace")

    def login(self):
        xml = self._get("/login_sid.lua?version=2")
        challenge = re.search(r"<Challenge>([^<]+)</Challenge>", xml).group(1)
        if not challenge.startswith("2$"):
            raise RuntimeError("box did not offer PBKDF2 login (version 2)")
        _, iter1, salt1, iter2, salt2 = challenge.split("$")
        h1 = pbkdf2_sha256(self.password.encode(), bytes.fromhex(salt1), int(iter1))
        h2 = pbkdf2_sha256(h1, bytes.fromhex(salt2), int(iter2))
        response = f"{salt2}${h2.hex()}"
        data = urllib.parse.urlencode({"username": self.user, "response": response}).encode()
        with urllib.request.urlopen(self.base + "/login_sid.lua?version=2", data=data, timeout=self.timeout) as r:
            xml = r.read().decode("utf-8", "replace")
        sid = re.search(r"<SID>([0-9a-f]+)</SID>", xml).group(1)
        if set(sid) == {"0"}:
            block = re.search(r"<BlockTime>(\d+)</BlockTime>", xml)
            raise RuntimeError(f"login failed (block time {block.group(1) if block else '?'} s)")
        self.sid = sid

    def logout(self):
        if self.sid:
            try:
                self._get(f"/login_sid.lua?version=2&logout=1&sid={self.sid}")
            except OSError:
                pass
            self.sid = None

    def api(self, method, resource, body=None):
        if not self.sid:
            self.login()
        req = urllib.request.Request(
            f"{self.base}/api/v0/{resource}",
            method=method,
            data=None if body is None else json.dumps(body).encode(),
            headers={"AUTHORIZATION": f"AVM-SID {self.sid}", "Content-Type": "application/json"},
        )
        with urllib.request.urlopen(req, timeout=self.timeout) as r:
            text = r.read().decode("utf-8", "replace")
        answer = json.loads(text) if text.strip() else None
        # Some FRITZ!OS 7.x boxes report a REST error inside an HTTP 200 response.
        errors = answer.get("errors") if isinstance(answer, dict) else None
        if errors:
            error = errors[0] if isinstance(errors, list) else None
            ext = error.get("extensions") if isinstance(error, dict) else None
            status = ext.get("httpStatusCode") if isinstance(ext, dict) else None
            if type(status) is not int or not 400 <= status <= 599:
                raise RuntimeError("FRITZ!Box REST API returned an error without a valid HTTP status")
            reason = ext.get("code")
            if not isinstance(reason, str) or not reason:
                reason = "FRITZ!Box REST API error"
            raise urllib.error.HTTPError(req.full_url, status, reason, {}, None)
        return answer

    def _legacy_aura(self, fields=None, verify=None):
        """Read or apply the complete legacy USB-Fernanschluss form."""
        if not self.sid:
            self.login()
        form = {"page": "usbRemo", "sid": self.sid, "sidRenew": "true"}
        if fields is not None:
            form.update({name: fields[key] for key, name in self.LEGACY_AURA_FIELDS.items()})
            form["apply"] = ""
        with urllib.request.urlopen(self.base + "/data.lua",
                                    data=urllib.parse.urlencode(form).encode(), timeout=self.timeout) as r:
            text = r.read().decode("utf-8", "replace")
        try:
            response = json.loads(text)
        except ValueError as e:
            raise RuntimeError("legacy USB-Fernanschluss response is not valid JSON") from e
        try:
            data = response["data"]
            if fields is not None and data.get("apply") != "ok":
                raise RuntimeError(f"legacy USB-Fernanschluss settings were not applied (apply={data.get('apply')!r})")
            remote = data["usbRemote"]
            settings = {key: str(remote[name]) for key, name in self.LEGACY_AURA_FIELDS.items()}
        except (KeyError, TypeError, AttributeError) as e:
            raise RuntimeError("legacy USB-Fernanschluss response missing settings") from e
        if any(value not in ("0", "1") for value in settings.values()):
            raise RuntimeError("invalid legacy USB-Fernanschluss settings")
        # Dependent checkboxes may be reported differently while the master switch is off.
        if verify and any(settings[key] != value for key, value in verify.items()):
            raise RuntimeError(f"legacy USB-Fernanschluss settings do not match: sent {verify}, box reports {settings}")
        return settings

    def get_aura(self):
        if self._aura_backend == "legacy":
            return self._legacy_aura()
        # A failed login must not be mistaken for an unsupported REST endpoint.
        if not self.sid:
            self.login()
        try:
            settings = self.api("GET", "generic/aura")
        except urllib.error.HTTPError as e:
            if e.code not in (400, 404):
                raise
            try:
                settings = self._legacy_aura()
            except Exception as legacy:
                raise RuntimeError(f"REST API: HTTP {e.code}, legacy page: {legacy}") from e
            self._aura_backend = "legacy"
            return settings
        self._aura_backend = "rest"
        return settings

    def set_aura(self, **fields):
        if self._aura_backend is None:
            self.get_aura()
        fields = {k: str(v) for k, v in fields.items()}
        if self._aura_backend == "legacy":
            if set(fields) - self.LEGACY_AURA_FIELDS.keys() or any(v not in ("0", "1") for v in fields.values()):
                raise ValueError("invalid legacy USB-Fernanschluss fields")
            # Unlike the REST endpoint, the old form expects all four checkboxes.
            # Read first for partial updates, but never require a read while the
            # service is off if the caller already knows all four values.
            if fields.keys() == self.LEGACY_AURA_FIELDS.keys():
                settings = dict(fields)
            else:
                settings = self._legacy_aura()
                settings.update(fields)
            return self._legacy_aura(settings, verify=fields)
        return self.api("PUT", "generic/aura", fields)


def aura_alive(box, timeout=5):
    """True if aurad answers SOAP (GetListInfo) within timeout."""
    try:
        Aura(box, timeout=timeout).call("GetListInfo")
        return True
    except (RuntimeError, OSError):
        return False


def device_free(box, handle, timeout=5):
    try:
        d = Aura(box, timeout=timeout).call("GetDeviceByHandle", NewDeviceHandle=handle)
        return d.get("NewStatus") == "0"
    except (RuntimeError, OSError):
        return False


def restart_aura(box, user, password, handle="65535", log=print, wait_device=60):
    """Toggle USB-Fernanschluss off/on via the web UI; wait until the device is offered and free."""
    web = FritzWeb(box, user, password)
    try:
        before = web.get_aura()
        log(f"aura setting before: { {k: before.get(k) for k in ('enabled', 'aura4other', 'aura4printer', 'aura4storage', 'status')} }")
        # Keep the original printer/storage choices even if an off-state read
        # reports different values. The enable write has all four fields.
        printer, storage = before.get("aura4printer", "0"), before.get("aura4storage", "0")
        try:
            try:
                web.set_aura(enabled=0)
                log("USB-Fernanschluss switched off")
            except Exception as e:
                # The write may have reached the box before the reply failed.
                log(f"switching off reported an error ({e}), switching back on")
            for _ in range(20):
                if not aura_alive(box, 2):
                    break
                time.sleep(1)
            time.sleep(2)
        finally:
            # Even an unexpected error during the wait must not prevent the
            # attempt to switch USB-Fernanschluss back on.
            web.set_aura(enabled=1, aura4other=1, aura4printer=printer, aura4storage=storage)
            log(f"USB-Fernanschluss switched on (other devices, printer={printer}, storage={storage})")
    finally:
        web.logout()
    end = time.monotonic() + wait_device
    while time.monotonic() < end:
        if device_free(box, handle, 3):
            log("aurad is back and the device is free")
            return True
        time.sleep(2)
    log("aurad restarted but the device is not offered as free yet")
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--box", default="192.168.178.1", help="FRITZ!Box IPv4 address")
    ap.add_argument("--cred", default="-", help="file with one line user:password (mode 600), or - for stdin")
    ap.add_argument("--handle", default="65535")
    ap.add_argument("cmd", choices=["get", "restart"])
    a = ap.parse_args()
    user, pw = load_cred(a.cred)
    if a.cmd == "get":
        web = FritzWeb(a.box, user, pw)
        try:
            print(json.dumps(web.get_aura(), indent=1))
        finally:
            web.logout()
    else:
        ok = restart_aura(a.box, user, pw, a.handle)
        sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
