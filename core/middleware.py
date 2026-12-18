"""
Mini Django - Middleware System
================================

Provides:

- Middleware pipeline system
- Authentication middleware
- CSRF middleware integration
- Messages attachment
- Before and after hooks
- Extensible architecture
"""

import asyncio

from core.auth import get_user_from_session
from core.csrf import csrf_middleware as csrf_check
from core.messages import get_messages


# =========================================================
# Middleware Registry
# =========================================================

MIDDLEWARE = []


def register_middleware(middleware_class):
    """
    Register a middleware class.
    """
    MIDDLEWARE.append(middleware_class())


# =========================================================
# Base Middleware Class
# =========================================================

class BaseMiddleware:
    """
    Middleware base class.
    """

    async def process_request(self, request):
        """
        Runs before view execution.
        Return HttpResponse to stop processing.
        """
        return None

    async def process_response(self, request, response):
        """
        Runs after view execution.
        Must return response.
        """
        return response


# =========================================================
# Authentication Middleware
# =========================================================

class AuthenticationMiddleware(BaseMiddleware):

    async def process_request(self, request):
        request.user = get_user_from_session(request)
        return None


# =========================================================
# CSRF Middleware
# =========================================================

class CSRFMiddleware(BaseMiddleware):

    async def process_request(self, request):
        error = csrf_check(request)
        if error:
            return error
        return None


# =========================================================
# Messages Middleware
# =========================================================

class MessagesMiddleware(BaseMiddleware):

    async def process_request(self, request):
        # Attach messages to request for templates
        request._messages = get_messages(request)
        return None


# =========================================================
# Default Middleware Registration
# =========================================================

register_middleware(AuthenticationMiddleware)
register_middleware(CSRFMiddleware)
register_middleware(MessagesMiddleware)


# =========================================================
# Middleware Execution Engine
# =========================================================

async def apply_middlewares(request, view_func):
    """
    Executes middleware chain.
    Returns:
        None -> continue to view
        HttpResponse -> stop execution
    """

    for middleware in MIDDLEWARE:
        result = await middleware.process_request(request)
        if result:
            return result

    return None


async def apply_response_middlewares(request, response):
    """
    Runs response phase middleware in reverse order.
    """

    for middleware in reversed(MIDDLEWARE):
        response = await middleware.process_response(request, response)

    return response