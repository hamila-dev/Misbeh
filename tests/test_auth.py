"""Real signed tokens, as in production, with our own key in place of the provider's."""

import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa
from jwt.algorithms import RSAAlgorithm

from misbeh.auth import DevVerifier, JwtVerifier, build_verifier
from misbeh.config import Settings
from misbeh.errors import NotSignedIn, Unavailable

pytestmark = pytest.mark.anyio

KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
ISSUER, AUDIENCE = "https://login.example", "misbeh"


@pytest.fixture
def verifier(monkeypatch: pytest.MonkeyPatch) -> JwtVerifier:
    jwk = RSAAlgorithm.to_jwk(KEY.public_key(), as_dict=True)
    keys = {"keys": [jwk | {"kid": "k1", "alg": "RS256", "use": "sig"}]}
    monkeypatch.setattr(jwt.PyJWKClient, "fetch_data", lambda _: keys)
    return JwtVerifier(ISSUER, AUDIENCE, "https://login.example/jwks")


def token(key: Any = KEY, algorithm: str = "RS256", kid: str = "k1", **changes: Any) -> str:
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": "user-1", "exp": int(time.time()) + 60}
    claims = {k: v for k, v in (claims | changes).items() if v is not None}
    return jwt.encode(claims, key, algorithm=algorithm, headers={"kid": kid})


async def test_a_good_token(verifier: JwtVerifier) -> None:
    assert await verifier.subject(token()) == "user-1"


@pytest.mark.parametrize(
    "bad",
    [
        token(aud="another-app"),
        token(aud=None),
        token(iss="https://evil.example"),
        token(exp=int(time.time()) - 60),
        token(exp=None),
        token(sub=None),
        token(sub=" "),
        token(sub="x" * 300),
        token(kid="unknown"),
        token(key=rsa.generate_private_key(public_exponent=65537, key_size=2048)),
        token(key="shared-secret" * 4, algorithm="HS256"),
        token(key="", algorithm="none"),
        "not-a-token",
        "dev-token-amira",
    ],
)
async def test_bad_tokens_are_refused(verifier: JwtVerifier, bad: str) -> None:
    with pytest.raises(NotSignedIn):
        await verifier.subject(bad)


async def test_an_unreachable_provider_is_not_the_users_fault() -> None:
    verifier = JwtVerifier(ISSUER, AUDIENCE, "http://127.0.0.1:1/jwks")
    with pytest.raises(Unavailable):
        await verifier.subject(token())


def test_the_settings_choose_the_verifier() -> None:
    assert isinstance(build_verifier(Settings()), DevVerifier)
    jwt_mode = {"auth_mode": "jwt", "jwt_issuer": ISSUER, "jwt_audience": AUDIENCE}
    settings = Settings.model_validate(jwt_mode | {"jwks_url": "https://login.example/jwks"})
    assert isinstance(build_verifier(settings), JwtVerifier)
