"""
Mini Django - Response System
=============================

Provides:

- HttpResponse
- JsonResponse
- redirect()
- Header management
- Cookie support
"""

import json


# =========================================================
# HTTP Status Reasons
# =========================================================

HTTP_STATUS_REASONS = {
    200: "OK",
    201: "Created",
    302: "Found",
    400: "Bad Request",
    401: "Unauthorized",
    403: "Forbidden",
    404: "Not Found",
    500: "Internal Server Error",
    413: "Payload Too Large",
}


# =========================================================
# Base HttpResponse
# =========================================================

class HttpResponse:
    """
    Base HTTP Response class.
    """

    def __init__(
        self,
        content="",
        status=200,
        content_type="text/html; charset=utf-8",
        headers=None,
    ):
        self.status = status
        self.reason = HTTP_STATUS_REASONS.get(status, "OK")

        if isinstance(content, str):
            content = content.encode("utf-8")

        self.content = content
        self.headers = {
            "Content-Type": content_type,
            "Content-Length": str(len(self.content)),
        }

        if headers:
            self.headers.update(headers)

        self.cookies = {}

    # =========================================================
    # Header Management
    # =========================================================

    def set_header(self, key, value):
        self.headers[key] = value

    # =========================================================
    # Cookie Management
    # =========================================================

    def set_cookie(
        self,
        key,
        value,
        path="/",
        http_only=True,
        secure=False,
        max_age=None,
    ):
        cookie = f"{key}={value}; Path={path}"

        if http_only:
            cookie += "; HttpOnly"

        if secure:
            cookie += "; Secure"

        if max_age:
            cookie += f"; Max-Age={max_age}"

        self.cookies[key] = cookie

    # =========================================================
    # Convert to Raw HTTP Bytes
    # =========================================================

    def to_http_bytes(self):
        status_line = f"HTTP/1.1 {self.status} {self.reason}\r\n"

        headers = ""
        for key, value in self.headers.items():
            headers += f"{key}: {value}\r\n"

        for cookie in self.cookies.values():
            headers += f"Set-Cookie: {cookie}\r\n"

        return (status_line + headers + "\r\n").encode() + self.content


# =========================================================
# JSON Response
# =========================================================

class JsonResponse(HttpResponse):
    """
    JSON Response helper.
    """

    def __init__(self, data, status=200, headers=None):
        content = json.dumps(data)
        super().__init__(
            content=content,
            status=status,
            content_type="application/json",
            headers=headers,
        )


# =========================================================
# Redirect Helper
# =========================================================

def redirect(url, status=302):
    """
    Return HTTP redirect response.
    """

    response = HttpResponse("", status=status)
    response.set_header("Location", url)
    return response
