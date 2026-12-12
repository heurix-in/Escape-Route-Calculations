"""Identity providers.

EVAQ signs people in through an ``IdentityProvider``.  Only the local provider
(user name + password held in the EVAQ database) is implemented.  The interface is
the seam for single sign-on: an OIDC or SAML provider returns an ``Identity`` with
its own ``provider`` name and the subject id from the identity provider, and
``AuthService.login_identity`` maps it to a pre-registered EVAQ account (column
``auth_provider`` + ``external_subject``).  No external provider is configured or
contacted by this code.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional, Protocol


@dataclass
class Identity:
    provider: str               # "local", or e.g. "oidc:<issuer>"
    subject: str                # local: the EVAQ user id; SSO: the IdP's stable subject id
    email: str = ""
    name: str = ""
    claims: dict = field(default_factory=dict)


class IdentityProvider(Protocol):
    name: str

    def authenticate(self, credentials: dict) -> Optional[Identity]:
        """Return the identity for these credentials, or None when they are not valid."""
        ...


class LocalPasswordProvider:
    """User name + password checked against the scrypt hash in the users table."""
    name = "local"

    def __init__(self, service):
        self.service = service

    def authenticate(self, credentials: dict) -> Optional[Identity]:
        u = self.service.check_password(credentials.get("username", ""), credentials.get("password", ""))
        if u is None:
            return None
        return Identity(provider="local", subject=u["id"], email=u["email"], name=u["name"])
