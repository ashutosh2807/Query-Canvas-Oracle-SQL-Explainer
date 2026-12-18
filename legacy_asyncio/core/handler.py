"""
Mini Django - Request Handler
=============================

This is the central request dispatcher.

Responsibilities:

- Parse raw HTTP request
- Create Request object
- Apply middleware
- Resolve URL
- Execute view (sync or async)
- Handle HttpResponse
- Save session
- Return proper HTTP bytes
"""

import asyncio
import traceback
import importlib
import mimetypes
import os
from urllib.parse import unquote, urlparse
from dotenv import load_dotenv

from core.request import Request
from core.response import HttpResponse
from core.middleware import AuthenticationMiddleware
from core.csrf import csrf_middleware

load_dotenv()
STATIC_PATH = os.getenv("STATIC_PATH", "static").strip("/\\")


# =========================================================
# Main Entry
# =========================================================

async def handle_request(raw_data):
    """
    Entry point called by server.
    Receives raw socket data.
    Returns full HTTP response bytes.
    """

    try:
        request = build_request(raw_data)

        static_response = serve_static(request.path)
        if static_response:
            return build_response(static_response)

        # Apply authentication middleware
        AuthenticationMiddleware()

        # Resolve URL
        view_func = resolve_view(request.path)

        if not view_func:
            return build_response(HttpResponse("<h1>404 Not Found</h1>", status=404))

        # Apply CSRF middleware
        csrf_error = csrf_middleware(request, view_func)
        if csrf_error:
            return csrf_error.encode()

        # Execute view
        response = await execute_view(view_func, request)

        # Ensure HttpResponse object
        if not isinstance(response, HttpResponse):
            response = HttpResponse(str(response))

        # Save session automatically
        request.save_session()

        # Attach session cookie if new session created
        cookie_header = request.get_session_cookie_header()
        if cookie_header:
            response.set_header("Set-Cookie", cookie_header)
        
        return response.to_http_bytes()

    except Exception as e:
        traceback.print_exc()
        return build_response(
            HttpResponse(
                "<h1>500 Internal Server Error</h1>",
                status=500
            )
        )


# =========================================================
# Build Request Object
# =========================================================

def serve_static(path):
    """Serve files from the configured static directory without path traversal."""
    prefix = f"/{STATIC_PATH}/"
    if not path.startswith(prefix):
        return None

    relative_path = unquote(path[len(prefix):])
    static_root = os.path.realpath(STATIC_PATH)
    file_path = os.path.realpath(os.path.join(static_root, relative_path))
    try:
        if os.path.commonpath((static_root, file_path)) != static_root:
            return HttpResponse("Not Found", status=404)
    except ValueError:
        return HttpResponse("Not Found", status=404)

    if not os.path.isfile(file_path):
        return HttpResponse("Not Found", status=404)

    with open(file_path, "rb") as static_file:
        content = static_file.read()
    content_type = mimetypes.guess_type(file_path)[0] or "application/octet-stream"
    return HttpResponse(
        content,
        content_type=f"{content_type}; charset=utf-8" if content_type.startswith("text/") or "javascript" in content_type else content_type,
        # Static assets change frequently during local development; always
        # revalidate so browsers don't keep an old graph renderer or theme.
        headers={"Cache-Control": "no-cache, must-revalidate"},
    )


# =========================================================
# Build Request Object
# =========================================================

def build_request(raw_data):
    """
    Parse raw HTTP request and return Request object.
    """

    request_text = raw_data.decode(errors="ignore")
    headers_body_split = request_text.split("\r\n\r\n", 1)

    header_part = headers_body_split[0]
    body_part = headers_body_split[1] if len(headers_body_split) > 1 else ""

    lines = header_part.split("\r\n")
    request_line = lines[0]

    method, full_path, _ = request_line.split()

    headers = {}
    for line in lines[1:]:
        if ": " in line:
            key, value = line.split(": ", 1)
            headers[key] = value

    parsed = urlparse(full_path)
    path = parsed.path

    return Request(
        method=method,
        path=full_path,
        headers=headers,
        body=body_part.encode()
    )


# =========================================================
# URL Resolver
# =========================================================

def resolve_view(path):
    """
    Resolve URL to view function from urls.py
    """

    try:
        urls = importlib.import_module("urls")
        urlpatterns = getattr(urls, "urlpatterns", {})
        return urlpatterns.get(path)
    except Exception:
        return None


# =========================================================
# Execute View
# =========================================================

async def execute_view(view_func, request):
    """
    Executes sync or async view properly.
    """

    if asyncio.iscoroutinefunction(view_func):
        return await view_func(request)

    return view_func(request)


# =========================================================
# Build Final HTTP Response
# =========================================================

def build_response(response):
    """
    Convert HttpResponse object into raw HTTP bytes.
    """

    status_line = f"HTTP/1.1 {response.status} {response.reason}\r\n"

    headers = ""
    for key, value in response.headers.items():
        headers += f"{key}: {value}\r\n"

    body = response.content

    return (status_line + headers + "\r\n").encode() + body
