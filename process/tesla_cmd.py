"""Signed vehicle commands through a local tesla-http-proxy.

The proxy (127.0.0.1:4443) signs each command with the app's key. This module only
adds the Fleet API access token and sends one command. It never calls wake_up.

Token file (owned by the teslife user, mode 600), same shape as the box token cache:
    {"access_token": "...", "refresh_token": "...", "expires_at": <ms>, "client_id": "..."}
A refresh writes the new refresh token back at once, because a Tesla refresh token
works only once. Nothing here prints a token, the VIN, or a key.
"""

from __future__ import annotations

import json
import os
import ssl
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

AUTH_TOKEN_URL = "https://auth.tesla.com/oauth2/v3/token"
DEFAULT_PROXY = "https://127.0.0.1:4443"
DEFAULT_CA = "/etc/tesla-http-proxy/tls-cert.pem"
DEFAULT_TOKEN = "/var/lib/teslife/tesla-cmd/token.json"
TIMEOUT_S = 20


class TokenStore:
    def __init__(self, path: str, opener: Callable[..., Any] | None = None, clock: Callable[[], float] = time.time):
        self.path = Path(path)
        self.opener = opener or urllib.request.urlopen
        self.clock = clock

    def _read(self) -> dict[str, Any]:
        return json.loads(self.path.read_text("utf-8"))

    def _write(self, data: dict[str, Any]) -> None:
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), prefix=".token-")
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(data, fh)
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def access_token(self) -> str:
        data = self._read()
        now_ms = self.clock() * 1000
        if data.get("access_token") and float(data.get("expires_at") or 0) > now_ms:
            return str(data["access_token"])
        refresh = data.get("refresh_token")
        client_id = data.get("client_id") or os.environ.get("TESLA_CLIENT_ID", "")
        if not refresh or not client_id:
            raise RuntimeError("token file has no refresh token or client id")
        body = urllib.parse.urlencode(
            {"grant_type": "refresh_token", "client_id": client_id, "refresh_token": refresh}
        ).encode()
        req = urllib.request.Request(
            AUTH_TOKEN_URL, data=body, method="POST",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )
        try:
            with self.opener(req, timeout=TIMEOUT_S) as res:
                reply = json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            raise RuntimeError(f"token refresh http {exc.code}") from None
        access = str(reply.get("access_token") or "")
        if not access:
            raise RuntimeError("token refresh returned no access token")
        expires_in = float(reply.get("expires_in") or 3600)
        data.update({
            "access_token": access,
            "refresh_token": reply.get("refresh_token") or refresh,
            "expires_at": int(now_ms + max(expires_in - 60, 30) * 1000),
            "client_id": client_id,
        })
        self._write(data)
        return access


class Commander:
    """set_sentry(vin, on) -> (ok, status). status never holds secrets."""

    def __init__(self, proxy: str, tokens: TokenStore, cafile: str | None = None,
                 opener: Callable[..., Any] | None = None):
        self.proxy = proxy.rstrip("/")
        self.tokens = tokens
        self.cafile = cafile
        self.opener = opener

    def _open(self, req: urllib.request.Request):
        if self.opener is not None:
            return self.opener(req, timeout=TIMEOUT_S)
        ctx = ssl.create_default_context(cafile=self.cafile) if self.cafile else ssl.create_default_context()
        ctx.check_hostname = False  # the proxy's own certificate is pinned by cafile
        return urllib.request.urlopen(req, timeout=TIMEOUT_S, context=ctx)

    def set_sentry(self, vin: str, on: bool) -> tuple[bool, str]:
        try:
            token = self.tokens.access_token()
        except (OSError, ValueError, RuntimeError) as exc:
            return False, f"token: {type(exc).__name__}"
        url = f"{self.proxy}/api/1/vehicles/{urllib.parse.quote(vin)}/command/set_sentry_mode"
        req = urllib.request.Request(
            url, data=json.dumps({"on": bool(on)}).encode(), method="POST",
            headers={"Content-Type": "application/json", "Authorization": f"Bearer {token}"},
        )
        try:
            with self._open(req) as res:
                code = getattr(res, "status", 200)
                reply = json.loads(res.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as exc:
            return False, f"http {exc.code}"
        except (urllib.error.URLError, TimeoutError, OSError, ValueError) as exc:
            return False, f"error {type(exc).__name__}"
        result = (reply.get("response") or {}) if isinstance(reply, dict) else {}
        if result.get("result") is True:
            return True, f"http {code}"
        reason = str(result.get("reason") or "rejected")[:60]
        return False, f"rejected: {reason}"


def from_env() -> Commander | None:
    """None when the token file is missing: the feature then stays idle."""
    token = os.environ.get("TESLIFE_CMD_TOKEN", DEFAULT_TOKEN)
    if not token or not Path(token).is_file():
        return None
    proxy = os.environ.get("TESLIFE_CMD_PROXY", DEFAULT_PROXY)
    ca = os.environ.get("TESLIFE_CMD_CA", DEFAULT_CA)
    return Commander(proxy, TokenStore(token), ca if ca and Path(ca).is_file() else None)
