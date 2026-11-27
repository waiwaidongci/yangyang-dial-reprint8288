"""Minimal fastapi.security stand-in for the package-free workflow harness."""


class HTTPAuthorizationCredentials:
    def __init__(self, credentials):
        self.credentials = credentials


class HTTPBearer:
    def __init__(self, auto_error=True):
        self.auto_error = auto_error
