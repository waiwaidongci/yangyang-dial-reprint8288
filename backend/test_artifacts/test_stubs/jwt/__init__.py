"""Minimal PyJWT stand-in for the package-free workflow harness."""


class InvalidTokenError(Exception):
    pass


def decode(token, *args, **kwargs):
    raise InvalidTokenError("stub decoder never accepts tokens")
