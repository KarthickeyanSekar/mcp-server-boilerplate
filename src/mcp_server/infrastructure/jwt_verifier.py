"""OAuth 2.1 resource-server token validation: JWT access tokens checked against the issuer's JWKS.

Implements the MCP authorization spec's resource-server side (decision 0011): signature from the
authorization server's published keys, exact issuer, audience bound to this server (RFC 8707),
expiry. The token itself is never logged or echoed.
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time

import jwt
from jwt import PyJWKClient

from ..domain.auth import InvalidToken, Principal

log = logging.getLogger("mcp_server.auth")

# Asymmetric only: a shared-secret (HS*) token could be minted by anyone holding the secret,
# and "none" is never accepted.
SAFE_ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "EdDSA")


class JwksTokenVerifier:
    def __init__(self, issuer: str, audience: str, jwks_url: str, algorithms: list[str],
                 leeway_s: int = 30, jwks_client: PyJWKClient | None = None):
        bad = [a for a in algorithms if a not in SAFE_ALGORITHMS]
        if bad:
            raise ValueError(f"unsupported token algorithms {bad}; allowed: {', '.join(SAFE_ALGORITHMS)}")
        self.issuer, self.audience, self.algorithms, self.leeway_s = issuer, audience, algorithms, leeway_s
        # Keys are cached for 10 minutes. A token naming an unknown key id (rotation) triggers a
        # refresh, at most once per REFRESH_INTERVAL_S, so junk `kid`s can't hammer the issuer.
        self._jwks = jwks_client or PyJWKClient(jwks_url, cache_jwk_set=True, lifespan=600, timeout=5)
        self._last_refresh = 0.0
        self._lock = threading.Lock()

    REFRESH_INTERVAL_S = 60.0

    def _signing_key(self, token: str):
        kid = jwt.get_unverified_header(token).get("kid")
        for refresh in (False, True):
            if refresh:
                with self._lock:
                    if time.monotonic() - self._last_refresh < self.REFRESH_INTERVAL_S:
                        break
                    self._last_refresh = time.monotonic()
            keys = self._jwks.get_signing_keys(refresh=refresh)
            match = [k for k in keys if kid is None or k.key_id == kid]
            if match:
                return match[0].key
        raise jwt.InvalidKeyError("no signing key matches the token")

    async def verify(self, token: str) -> Principal:
        # PyJWKClient fetches over blocking HTTP on a cache miss: keep it off the event loop.
        return await asyncio.to_thread(self._verify_sync, token)

    def _verify_sync(self, token: str) -> Principal:
        try:
            key = self._signing_key(token)
            claims = jwt.decode(
                token, key, algorithms=self.algorithms, audience=self.audience, issuer=self.issuer,
                leeway=self.leeway_s, options={"require": ["exp", "iss", "aud", "sub"]},
            )
        except jwt.ExpiredSignatureError as exc:
            raise InvalidToken("token expired") from exc
        except jwt.InvalidAudienceError as exc:
            raise InvalidToken("token was not issued for this server (audience)") from exc
        except jwt.InvalidIssuerError as exc:
            raise InvalidToken("token issuer is not trusted") from exc
        except jwt.PyJWKClientConnectionError as exc:
            log.warning("jwks fetch failed", extra={"error": type(exc).__name__})
            raise InvalidToken("cannot verify token right now") from exc
        except jwt.PyJWTError as exc:
            raise InvalidToken("invalid token") from exc
        return Principal(subject=str(claims["sub"]), scopes=_scopes(claims),
                         client_id=claims.get("client_id") or claims.get("azp"))


def _scopes(claims: dict) -> frozenset[str]:
    """OAuth `scope` (space-separated string) or `scp` (string or list, used by Entra ID / Okta)."""
    raw = claims.get("scope") or claims.get("scp") or ""
    items = raw.split() if isinstance(raw, str) else [str(s) for s in raw or []]
    return frozenset(items)
