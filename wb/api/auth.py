"""Local API authentication helpers.

No HTTP server is enabled in phase 10. These helpers define the expected auth
boundary for future routes.
"""


class ApiAuthError(PermissionError):
    pass


def validate_local_api_key(expected_key: str | None, provided_key: str | None) -> bool:
    if not expected_key:
        return True
    return bool(provided_key) and provided_key == expected_key


def require_local_api_key(expected_key: str | None, provided_key: str | None) -> None:
    if not validate_local_api_key(expected_key, provided_key):
        raise ApiAuthError("Invalid local API key.")


__all__ = ["ApiAuthError", "validate_local_api_key", "require_local_api_key"]
