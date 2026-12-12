"""Signed calls to the Mira service (mira-app docs/spec/permissions.md).

Every call carries, beside the token, a JWT in the header X-Mira-Call:
signed with the integration's own Ed25519 key, bound to the call's method,
path and body, living 60 seconds, naming whom the call is for. The private
key stays in the config entry; the service keeps only the public key,
handed over at the pairing or carried in the JWT's header on first use.
"""

from __future__ import annotations

import base64
import hashlib
import json
import secrets
import time
from collections.abc import Callable
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat

from .const import CONF_PRIVATE_KEY

HEADER_CALL = "X-Mira-Call"
CALL_TYPE = "mira-call+jwt"
CALL_LIFE = 60

# Whom a call is for (the JWT's "for").
FOR_INTEGRATION: dict[str, Any] = {"integration": True}
FOR_AUTOMATION: dict[str, Any] = {"automation": True}


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def new_private_key() -> str:
    """A new Ed25519 private key, as the config entry keeps it (base64url)."""
    raw = Ed25519PrivateKey.generate().private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())
    return _b64(raw)


def for_context(context: Any = None, satellite_id: str | None = None, device_id: str | None = None) -> dict[str, Any]:
    """Whom a call is for, from Home Assistant's context of what the
    integration is doing: its user, else a satellite, else an automation."""
    user_id = getattr(context, "user_id", None) if context is not None else None
    if user_id:
        return {"user": user_id}
    if satellite_id:
        out: dict[str, Any] = {"satellite": satellite_id}
        if device_id:
            out["device"] = device_id
        return out
    return dict(FOR_AUTOMATION)


class Signer:
    """Signs the calls of one config entry with its key."""

    def __init__(self, private_key: str, issuer: str, now: Callable[[], float] = time.time) -> None:
        raw = base64.urlsafe_b64decode(private_key + "=" * (-len(private_key) % 4))
        self._key = Ed25519PrivateKey.from_private_bytes(raw)
        pub = self._key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
        self.public_key = _b64(pub)
        # The key's id as the service computes it: the start of its SHA-256.
        self.key_id = _b64(hashlib.sha256(pub).digest()[:12])
        self._issuer = issuer
        self._now = now

    def jwt(self, method: str, path: str, body: bytes, on_behalf: dict[str, Any]) -> str:
        """The JWT for one call."""
        header = {
            "alg": "EdDSA",
            "typ": CALL_TYPE,
            "kid": self.key_id,
            "jwk": {"kty": "OKP", "crv": "Ed25519", "x": self.public_key},
        }
        now = int(self._now())
        claims = {
            "iss": self._issuer,
            "iat": now,
            "exp": now + CALL_LIFE,
            "jti": secrets.token_urlsafe(16),
            "htm": method.upper(),
            "htu": path.split("?", 1)[0],
            "bh": _b64(hashlib.sha256(body).digest()),
            "for": on_behalf,
        }
        signing_input = (
            _b64(json.dumps(header, separators=(",", ":")).encode())
            + "."
            + _b64(json.dumps(claims, separators=(",", ":")).encode())
        )
        return signing_input + "." + _b64(self._key.sign(signing_input.encode()))


def entry_signer(hass: Any, entry: Any) -> Signer:
    """The signer of a config entry: its key, made and kept once when an
    entry from before signed calls has none (the service pins it on the
    first signed call)."""
    key = entry.data.get(CONF_PRIVATE_KEY)
    if not key:
        key = new_private_key()
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_PRIVATE_KEY: key})
    return Signer(key, entry.entry_id)
