"""
Mini Django - Permissions System
================================

Provides:

- Permission checking utilities
- permission_required decorator
- Multiple permission support
- AND / OR logic
- Superuser bypass
- Async + Sync compatibility
"""

import inspect
from functools import wraps

from core.response import HttpResponse, redirect


# =========================================================
# Permission Utilities
# =========================================================

def has_permission(user, permission):
    """
    Check single permission.
    Superuser automatically passes.
    """
    if not user.is_authenticated:
        return False

    if user.is_superuser:
        return True

    return permission in getattr(user, "permissions", [])


def has_permissions(user, permissions, require_all=True):
    """
    Check multiple permissions.

    require_all=True  -> user must have ALL permissions (AND)
    require_all=False -> user must have ANY permission (OR)
    """

    if not user.is_authenticated:
        return False

    if user.is_superuser:
        return True

    if require_all:
        return all(has_permission(user, perm) for perm in permissions)

    return any(has_permission(user, perm) for perm in permissions)


# =========================================================
# Decorator
# =========================================================

def permission_required(
    permissions,
    login_url="/login",
    raise_exception=False,
    require_all=True,
):
    """
    Decorator to require permission(s).

    Example:
        @permission_required("blog.add_post")

        @permission_required(
            ["blog.add_post", "blog.change_post"],
            require_all=True
        )

    Parameters:
        permissions   -> str or list
        login_url     -> redirect URL if not authenticated
        raise_exception -> if True, return 403 instead of redirect
        require_all   -> AND (True) / OR (False)
    """

    if isinstance(permissions, str):
        permissions = [permissions]

    def decorator(view_func):

        is_async = inspect.iscoroutinefunction(view_func)

        @wraps(view_func)
        async def async_wrapper(request, *args, **kwargs):
            # Not authenticated
            if not request.user.is_authenticated:
                return redirect(login_url)

            # Permission check
            if not has_permissions(
                request.user,
                permissions,
                require_all=require_all
            ):
                if raise_exception:
                    return HttpResponse(
                        "<h1>403 Forbidden - Permission Denied</h1>",
                        status=403
                    )
                return redirect(login_url)

            return await view_func(request, *args, **kwargs)

        @wraps(view_func)
        def sync_wrapper(request, *args, **kwargs):
            # Not authenticated
            if not request.user.is_authenticated:
                return redirect(login_url)

            # Permission check
            if not has_permissions(
                request.user,
                permissions,
                require_all=require_all
            ):
                if raise_exception:
                    return HttpResponse(
                        "<h1>403 Forbidden - Permission Denied</h1>",
                        status=403
                    )
                return redirect(login_url)

            return view_func(request, *args, **kwargs)

        return async_wrapper if is_async else sync_wrapper

    return decorator