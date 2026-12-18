"""
Mini Django - CSRF Protection System
=====================================

Provides:

- Per-session CSRF tokens
- Secure token generation
- Token validation
- Middleware integration
- Exempt decorator support
"""

import secrets
import hmac


# =========================================================
# Constants
# =========================================================

CSRF_SESSION_KEY = "_csrf_token"
CSRF_FORM_FIELD = "csrfmiddlewaretoken"


# =========================================================
# Token Generation
# =========================================================

def generate_csrf_token():
    """
    Generate cryptographically secure CSRF token.
    """
    return secrets.token_hex(32)


def get_csrf_token(request):
    """
    Retrieve or create CSRF token bound to session.
    """

    token = request.session.get(CSRF_SESSION_KEY)

    if not token:
        token = generate_csrf_token()
        request.session[CSRF_SESSION_KEY] = token

    return token


# =========================================================
# Constant-Time Comparison
# =========================================================

def _constant_time_compare(val1, val2):
    """
    Prevent timing attacks.
    """
    if not (isinstance(val1, str) and isinstance(val2, str)):
        return False
    return hmac.compare_digest(val1, val2)


# =========================================================
# Validation
# =========================================================

def validate_csrf(request):
    """
    Validate CSRF token for POST requests.

    Returns:
        True  -> valid
        False -> invalid
    """

    if request.method != "POST":
        return True

    session_token = request.session.get(CSRF_SESSION_KEY)
    form_token = request.POST.get(CSRF_FORM_FIELD)

    if not session_token or not form_token:
        return False

    return _constant_time_compare(session_token, form_token)


# =========================================================
# Decorator to Exempt Views
# =========================================================

def csrf_exempt(view_func):
    """
    Mark a view as CSRF exempt.
    """
    view_func._csrf_exempt = True
    return view_func


def is_csrf_exempt(view_func):
    return getattr(view_func, "_csrf_exempt", False)


# =========================================================
# Middleware Entry Point
# =========================================================

def csrf_middleware(request, view_func=None):
    """
    Middleware-style CSRF validation.

    Usage inside handler:

        error = csrf_middleware(request, view_func)
        if error:
            return error
    """

    # Ensure token exists for template rendering
    get_csrf_token(request)

    # Skip if exempt
    if view_func and is_csrf_exempt(view_func):
        return None

    if not validate_csrf(request):
        return (
            "HTTP/1.1 403 Forbidden\r\n"
            "Content-Type: text/html\r\n\r\n"
            "<h1>403 Forbidden - CSRF Verification Failed</h1>"
        )

    return None