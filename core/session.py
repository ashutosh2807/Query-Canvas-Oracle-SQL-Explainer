"""
Mini Django - Session Engine
============================

Provides:

- Secure session ID generation
- In-memory session store
- Expiry handling
- Thread-safe storage
"""

import secrets
import time
import threading


# =========================================================
# Configuration
# =========================================================

SESSION_COOKIE_NAME = "sessionid"
SESSION_EXPIRY_SECONDS = 60 * 60  # 1 hour


# =========================================================
# In-Memory Session Store
# =========================================================

_SESSION_STORE = {}
_SESSION_LOCK = threading.Lock()


# =========================================================
# Utilities
# =========================================================

def generate_session_id():
    """
    Generate secure random session ID.
    """
    return secrets.token_hex(32)


def _current_time():
    return int(time.time())


# =========================================================
# Session Operations
# =========================================================

def create_session():
    """
    Create new session.
    Returns (session_id, session_data_dict)
    """

    session_id = generate_session_id()

    with _SESSION_LOCK:
        _SESSION_STORE[session_id] = {
            "data": {},
            "expiry": _current_time() + SESSION_EXPIRY_SECONDS,
        }

    return session_id, _SESSION_STORE[session_id]["data"]


def get_session(session_id):
    """
    Retrieve session data.
    Returns session dict or None if invalid/expired.
    """

    with _SESSION_LOCK:
        session = _SESSION_STORE.get(session_id)

        if not session:
            return None

        if session["expiry"] < _current_time():
            # Expired session
            del _SESSION_STORE[session_id]
            return None

        # Renew expiry on access (sliding expiration)
        session["expiry"] = _current_time() + SESSION_EXPIRY_SECONDS

        return session["data"]


def save_session(session_id, data):
    """
    Save session data and refresh expiry.
    """

    with _SESSION_LOCK:
        _SESSION_STORE[session_id] = {
            "data": data,
            "expiry": _current_time() + SESSION_EXPIRY_SECONDS,
        }


def delete_session(session_id):
    """
    Delete session completely.
    """

    with _SESSION_LOCK:
        _SESSION_STORE.pop(session_id, None)


# =========================================================
# Cleanup Utility (Optional)
# =========================================================

def cleanup_expired_sessions():
    """
    Remove expired sessions from store.
    Can be called periodically.
    """

    now = _current_time()

    with _SESSION_LOCK:
        expired_keys = [
            sid for sid, session in _SESSION_STORE.items()
            if session["expiry"] < now
        ]

        for sid in expired_keys:
            del _SESSION_STORE[sid]