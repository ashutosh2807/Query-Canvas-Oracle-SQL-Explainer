"""
Mini Django Core Package
========================

This package provides the internal framework components:

- Request / Response system
- Session handling
- Authentication system
- Permissions system
- Middleware system
- Template engine
- Messages framework
- Admin utilities

All public APIs are exposed here for cleaner imports.
"""

# =========================================================
# Request / Response
# =========================================================

from .request import Request
from .response import HttpResponse, JsonResponse, redirect


# =========================================================
# Sessions
# =========================================================

from .session import (
    create_session,
    get_session,
    save_session,
)


# =========================================================
# Authentication
# =========================================================

from .auth import (
    authenticate,
    login,
    logout,
    register_user,
    get_user_from_session,
    User,
    AnonymousUser,
)


# =========================================================
# Permissions
# =========================================================

from .permissions import permission_required


# =========================================================
# Decorators
# =========================================================

from .decorators import login_required


# =========================================================
# Messages
# =========================================================

from .messages import (
    add_message,
    get_messages,
)


# =========================================================
# Template Engine
# =========================================================

from .template_engine import render


# =========================================================
# Middleware
# =========================================================

from .middleware import (
    AuthenticationMiddleware,
    CSRFMiddleware,
)


# =========================================================
# Admin
# =========================================================

from .admin import admin_dashboard


# =========================================================
# Version
# =========================================================

__version__ = "2.0.0"


# =========================================================
# What gets imported with: from core import *
# =========================================================

__all__ = [
    # Request / Response
    "Request",
    "HttpResponse",
    "JsonResponse",
    "redirect",

    # Auth
    "authenticate",
    "login",
    "logout",
    "register_user",
    "get_user_from_session",
    "User",
    "AnonymousUser",

    # Permissions / Decorators
    "permission_required",
    "login_required",

    # Sessions
    "create_session",
    "get_session",
    "save_session",

    # Messages
    "add_message",
    "get_messages",

    # Template
    "render",

    # Middleware
    "authentication_middleware",
    "csrf_middleware",

    # Admin
    "admin_dashboard",
]