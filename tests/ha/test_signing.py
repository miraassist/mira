"""The integration's signed calls (mira-app docs/spec/permissions.md, step 2)."""

import base64
import hashlib
import json

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from homeassistant.core import Context
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from custom_components.mira.api import MiraClient
from custom_components.mira.signing import HEADER_CALL, Signer, for_context, new_private_key

from .conftest import AGENT_URL


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def _parts(jwt: str) -> tuple[dict, dict]:
    head, claims, _sig = jwt.split(".")
    return json.loads(_b64d(head)), json.loads(_b64d(claims))


def test_the_key_id_is_the_services():
    # The same fixed key as internal/access's TestKeyIDIsTheIntegrations: both sides name a key alike.
    signer = Signer(base64.urlsafe_b64encode(bytes(range(32))).rstrip(b"=").decode(), "entry")
    assert signer.key_id == "Vkdap1RjR0wChd9d"


async def test_pm33_a_new_integration_works_with_an_old_service(hass, aioclient_mock):
    """PM-33: the new integration calls with its token and X-Mira-Call; an old service reads only the token."""
    aioclient_mock.post(f"{AGENT_URL}/v1/messages", json={"id": "m1"})
    signer = Signer(new_private_key(), "entry-1")
    client = MiraClient(async_get_clientsession(hass), AGENT_URL, "secret", signer)
    assert await client.send_message({"text": "hallo"}, on_behalf=for_context(Context(user_id="anna"))) == {"id": "m1"}
    call = aioclient_mock.mock_calls[-1]
    headers = call[3]
    assert headers["Authorization"] == "Bearer secret"
    head, claims = _parts(headers[HEADER_CALL])
    # The JWT binds this call: method, path, the body's hash, 60 s, whom it is for.
    assert head["alg"] == "EdDSA" and head["typ"] == "mira-call+jwt" and head["kid"] == signer.key_id
    assert head["jwk"]["x"] == signer.public_key
    assert claims["htm"] == "POST" and claims["htu"] == "/v1/messages" and claims["exp"] - claims["iat"] == 60
    assert claims["for"] == {"user": "anna"} and claims["iss"] == "entry-1" and claims["jti"]
    sent = async_get_clientsession(hass)._json_serialize({"text": "hallo"})
    sent = sent.encode() if isinstance(sent, str) else sent
    assert claims["bh"] == base64.urlsafe_b64encode(hashlib.sha256(sent).digest()).rstrip(b"=").decode()
    # The signature verifies with the public key the service pins.
    h, c, sig = headers[HEADER_CALL].split(".")
    Ed25519PublicKey.from_public_bytes(_b64d(signer.public_key)).verify(_b64d(sig), f"{h}.{c}".encode())


def test_whom_a_call_is_for():
    assert for_context(Context(user_id="ben")) == {"user": "ben"}
    assert for_context(Context(), "assist_satellite.kueche", "d1") == {
        "satellite": "assist_satellite.kueche",
        "device": "d1",
    }
    assert for_context(Context()) == {"automation": True}
    assert for_context(None) == {"automation": True}


async def test_the_pairing_hands_over_the_public_key(hass, aioclient_mock):
    aioclient_mock.post(f"{AGENT_URL}/v1/pair", json={"token": "t"})
    client = MiraClient(async_get_clientsession(hass), AGENT_URL, "")
    signer = Signer(new_private_key(), "")
    assert await client.pair("", "http://ha", "x", None, public_key=signer.public_key) == "t"
    assert aioclient_mock.mock_calls[-1][2]["public_key"] == signer.public_key


async def test_the_integrations_own_calls_are_for_the_integration(hass, aioclient_mock):
    aioclient_mock.get(f"{AGENT_URL}/v1/status", json={})
    signer = Signer(new_private_key(), "e")
    client = MiraClient(async_get_clientsession(hass), AGENT_URL, "secret", signer)
    await client.status()
    _, claims = _parts(aioclient_mock.mock_calls[-1][3][HEADER_CALL])
    assert claims["for"] == {"integration": True}
