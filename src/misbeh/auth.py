"""Who is calling. The answer comes only from the verified token."""

import asyncio
from typing import Protocol

import jwt

from .config import Settings
from .errors import NotSignedIn, Unavailable
from .logging import get_logger

log = get_logger(__name__)

# Local sign-in only. Settings refuse it in production.
DEV_TOKENS = {"dev-token-amira": "dev|amira", "dev-token-karim": "dev|karim"}


class TokenVerifier(Protocol):
    async def subject(self, token: str) -> str: ...


class DevVerifier:
    async def subject(self, token: str) -> str:
        if token not in DEV_TOKENS:
            raise NotSignedIn("Unknown token.")
        return DEV_TOKENS[token]


class JwtVerifier:
    """Tokens from any OpenID Connect provider: checks signature, issuer, audience and expiry."""

    def __init__(self, issuer: str, audience: str, jwks_url: str) -> None:
        self._issuer = issuer
        self._audience = audience
        self._keys = jwt.PyJWKClient(jwks_url, cache_jwk_set=True, lifespan=600, timeout=5)

    async def subject(self, token: str) -> str:
        try:
            # Fetching the keys blocks, so it runs outside the event loop.
            key = await asyncio.to_thread(self._keys.get_signing_key_from_jwt, token)
            claims = jwt.decode(
                token,
                key,
                algorithms=["RS256", "ES256"],
                issuer=self._issuer,
                audience=self._audience,
                options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.PyJWKClientConnectionError as exc:
            log.error("sign_in_keys_unreachable", error=type(exc).__name__)
            raise Unavailable("Sign-in is not reachable right now. Try again.") from None
        except jwt.PyJWTError as exc:
            log.info("token_refused", reason=type(exc).__name__)
            raise NotSignedIn("Sign in again.") from None
        subject = claims["sub"]
        if not subject.strip() or len(subject) > 255:
            raise NotSignedIn("Sign in again.")
        return subject


def build_verifier(settings: Settings) -> TokenVerifier:
    if settings.auth_mode == "jwt" and settings.jwt_issuer and settings.jwt_audience:
        return JwtVerifier(settings.jwt_issuer, settings.jwt_audience, settings.jwks_url or "")
    return DevVerifier()
