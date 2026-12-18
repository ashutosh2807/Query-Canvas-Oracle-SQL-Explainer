"""
Mini Django - Authentication System
====================================

Provides:

- User & AnonymousUser models
- Password hashing (PBKDF2 + salt)
- User storage (JSON-based)
- Login / Logout
- Session integration
- Backend-based authentication
"""

import os
import json
import base64
import hashlib

from core.session import save_session
from core.auth_backend import authenticate as backend_authenticate, get_user as backend_get_user


USERS_FILE = "users.json"

# =========================================================
# Password Hashing (PBKDF2 + Salt)
# =========================================================

def hash_password(password, salt=None):
    """
    Hash password using PBKDF2-HMAC-SHA256 with 100,000 iterations.
    """

    if not salt:
        salt = os.urandom(16)

    dk = hashlib.pbkdf2_hmac(
        "sha256",
        password.encode(),
        salt,
        100000
    )

    return base64.b64encode(salt + dk).decode()


def verify_password(stored_password, provided_password):
    """
    Verify password against stored PBKDF2 hash.
    """

    decoded = base64.b64decode(stored_password.encode())
    salt = decoded[:16]
    stored_hash = decoded[16:]

    new_hash = hashlib.pbkdf2_hmac(
        "sha256",
        provided_password.encode(),
        salt,
        100000
    )

    return new_hash == stored_hash


# =========================================================
# User Models
# =========================================================

class User:
    def __init__(
        self,
        username,
        is_staff=False,
        is_superuser=False,
        permissions=None,
    ):
        self.username = username
        self.is_authenticated = True
        self.is_staff = is_staff
        self.is_superuser = is_superuser
        self.permissions = permissions or []

    def has_perm(self, perm):
        return self.is_superuser or perm in self.permissions

    def __str__(self):
        return self.username


class AnonymousUser:
    username = None
    is_authenticated = False
    is_staff = False
    is_superuser = False
    permissions = []

    def has_perm(self, perm):
        return False

    def __str__(self):
        return "AnonymousUser"


# =========================================================
# User Storage (JSON File)
# =========================================================

def load_users():
    if not os.path.exists(USERS_FILE):
        return {}

    with open(USERS_FILE, "r") as f:
        return json.load(f)


def save_users(users):
    with open(USERS_FILE, "w") as f:
        json.dump(users, f, indent=4)


# =========================================================
# Public Auth API
# =========================================================

def register_user(
    username,
    password,
    is_staff=False,
    is_superuser=False,
    permissions=None,
):
    """
    Register a new user.
    """

    users = load_users()

    if username in users:
        return False

    users[username] = {
        "password": hash_password(password),
        "is_staff": is_staff,
        "is_superuser": is_superuser,
        "permissions": permissions or [],
    }

    save_users(users)
    return True


def authenticate(request=None, **credentials):
    """
    Delegate authentication to backend system.
    """
    return backend_authenticate(request=request, **credentials)


def login(request, user):
    """
    Attach user to session.
    """

    request.session["user"] = user.username
    request.user = user

    # Ensure session is saved
    save_session(request._session_id, request.session)


def logout(request):
    """
    Remove user from session.
    """

    request.session.pop("user", None)
    request.user = AnonymousUser()

    save_session(request._session_id, request.session)


def get_user_from_session(request):
    """
    Load user object from session.
    """

    username = request.session.get("user")

    if not username:
        return AnonymousUser()

    return backend_get_user(username)