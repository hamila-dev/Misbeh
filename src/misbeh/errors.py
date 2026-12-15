"""Errors whose message is safe to show to the caller."""


class MisbehError(Exception):
    status = 500
    code = "error"


class TooLarge(MisbehError):
    status, code = 413, "too_large"


class NotSignedIn(MisbehError):
    status, code = 401, "not_signed_in"


class NotFound(MisbehError):
    status, code = 404, "not_found"


class Conflict(MisbehError):
    status, code = 409, "conflict"


class LimitReached(MisbehError):
    status, code = 429, "limit_reached"


class Unavailable(MisbehError):
    status, code = 503, "unavailable"


class ModelUnavailable(Unavailable):
    """The language model did not answer, or never gave a valid answer."""

    code = "model_unavailable"
