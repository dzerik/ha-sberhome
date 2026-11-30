"""Safe, credential-free failures for local SberCast audio."""

from ..exceptions import AuthError, NetworkError


class CastAuthError(AuthError):
    """The trusted backend did not supply valid audio credentials."""


class CastCertificateError(CastAuthError):
    """The LAN certificate does not match the trusted backend certificate."""


class CastProtocolError(NetworkError):
    """The receiver rejected or failed to acknowledge an audio command."""
