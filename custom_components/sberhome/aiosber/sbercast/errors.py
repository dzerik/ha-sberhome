"""Safe, credential-free failures for local SberCast audio."""

from ..exceptions import AuthError, NetworkError


class CastAuthError(AuthError):
    """The trusted backend did not supply valid audio credentials."""


class CastCertificateError(CastAuthError):
    """The LAN certificate does not match the trusted backend certificate."""


class CastProtocolError(NetworkError):
    """The receiver rejected or failed to acknowledge an audio command."""

    def __init__(self, message: str, *, diagnostic_code: str = "protocol_error") -> None:
        super().__init__(message)
        self.diagnostic_code = diagnostic_code


class CastClockError(CastProtocolError):
    """Clock failure with relative timing only, never raw timestamps or peer IDs."""

    def __init__(
        self,
        message: str,
        *,
        diagnostic_code: str,
        age_us: int | None = None,
        sample_count: int = 0,
        intersection_width_us: int | None = None,
        sequence: int | None = None,
    ) -> None:
        super().__init__(message, diagnostic_code=diagnostic_code)
        self.age_us = age_us
        self.sample_count = sample_count
        self.intersection_width_us = intersection_width_us
        self.sequence = sequence
