"""
Mini Django - View Decorators
=============================

Provides:

- login_required
- staff_required
- superuser_required

Supports:
- Sync views
- Async views
- Redirect handling
- Permission integration
"""

import inspect
from functools import wraps

from core.response import redirect, HttpResponse


# =========================================================
# Utility
# =========================================================

def _is_async_view(view_func):
    return inspect.iscoroutinefunction(view_func)


# =========================================================
# Login Required
# =========================================================

def login_required(view_func):
    """
    Require authenticated user.
    Redirects to /login if not authenticated.
    """

    if _is_async_view(view_func):

        @wraps(view_func)
        async def async_wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect("/login")
            return await view_func(request, *args, **kwargs)

        return async_wrapper

    else:

        @wraps(view_func)
        def sync_wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect("/login")
            return view_func(request, *args, **kwargs)

        return sync_wrapper


# =========================================================
# Staff Required
# =========================================================

def staff_required(view_func):
    """
    Require authenticated staff user.
    """

    if _is_async_view(view_func):

        @wraps(view_func)
        async def async_wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect("/login")

            if not request.user.is_staff:
                return HttpResponse(
                    "<h1>403 Forbidden - Staff Only</h1>",
                    status=403
                )

            return await view_func(request, *args, **kwargs)

        return async_wrapper

    else:

        @wraps(view_func)
        def sync_wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect("/login")

            if not request.user.is_staff:
                return HttpResponse(
                    "<h1>403 Forbidden - Staff Only</h1>",
                    status=403
                )

            return view_func(request, *args, **kwargs)

        return sync_wrapper


# =========================================================
# Superuser Required
# =========================================================

def superuser_required(view_func):
    """
    Require authenticated superuser.
    """

    if _is_async_view(view_func):

        @wraps(view_func)
        async def async_wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect("/login")

            if not request.user.is_superuser:
                return HttpResponse(
                    "<h1>403 Forbidden - Superuser Only</h1>",
                    status=403
                )

            return await view_func(request, *args, **kwargs)

        return async_wrapper

    else:

        @wraps(view_func)
        def sync_wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                return redirect("/login")

            if not request.user.is_superuser:
                return HttpResponse(
                    "<h1>403 Forbidden - Superuser Only</h1>",
                    status=403
                )

            return view_func(request, *args, **kwargs)

        return sync_wrapper