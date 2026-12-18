"""
Mini Django - Authentication Backends
=====================================

Provides pluggable authentication backend system.

Backends must implement:
    authenticate(request, **credentials)
    get_user(username)

This mimics Django's authentication backend design.
"""



# =========================================================
# Base Authentication Backend
# =========================================================

class BaseAuthBackend:
    """
    Base class for all authentication backends.
    """

    def authenticate(self, request=None, **credentials):
        raise NotImplementedError

    def get_user(self, username):
        raise NotImplementedError


# =========================================================
# Username + Password Backend
# =========================================================

class UsernamePasswordBackend(BaseAuthBackend):
    """
    Default authentication backend.
    Authenticates using username + password.
    """

    def authenticate(self, request=None, username=None, password=None):
        if not username or not password:
            return None
        from core.auth  import (
            load_users,
            User,
            verify_password,
        )

        users = load_users()
        user_data = users.get(username)

        if not user_data:
            return None

        stored_password = user_data.get("password")

        if not stored_password:
            return None

        if not verify_password(stored_password, password):
            return None

        return User(
            username=username,
            is_staff=user_data.get("is_staff", False),
            is_superuser=user_data.get("is_superuser", False),
            permissions=user_data.get("permissions", []),
        )

    def get_user(self, username):
        from core.auth  import (
            load_users,
            User,
            AnonymousUser,
        )
        users = load_users()
        user_data = users.get(username)

        if not user_data:
            return AnonymousUser()

        return User(
            username=username,
            is_staff=user_data.get("is_staff", False),
            is_superuser=user_data.get("is_superuser", False),
            permissions=user_data.get("permissions", []),
        )


# =========================================================
# Backend Registry
# =========================================================

AUTHENTICATION_BACKENDS = [
    UsernamePasswordBackend(),
]


# =========================================================
# Public Authentication Interface
# =========================================================

def authenticate(request=None, **credentials):
    """
    Tries all registered backends.
    Returns first successful user or None.
    """

    for backend in AUTHENTICATION_BACKENDS:
        user = backend.authenticate(request=request, **credentials)
        if user:
            return user

    return None


def get_user(username):
    """
    Loads user from first backend that finds it.
    """
    from core.auth  import (
            AnonymousUser,
        )

    for backend in AUTHENTICATION_BACKENDS:
        user = backend.get_user(username)
        if user and user.is_authenticated:
            return user

    return AnonymousUser()