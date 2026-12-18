"""
Mini Django - Request Object
============================

Provides:

- HTTP method
- Path
- Headers
- GET / POST parsing
- JSON parsing
- Cookie parsing
- Session loading
- User attachment
"""

import urllib.parse
import json
from http import cookies

from core.session import (
    get_session,
    create_session,
    save_session,
    SESSION_COOKIE_NAME,
)
from core.auth import get_user_from_session


class Request:
    """
    Represents a single HTTP request.
    """

    def __init__(self, method, path, headers=None, body=b""):
        self.method = method.upper()
        self.raw_path = path
        self.headers = headers or {}
        self.body = body

        self.path = ""
        self.GET = {}
        self.POST = {}
        self.json = None
        self.COOKIES = {}

        self.session = {}
        self._session_id = None
        self._new_session = False

        self.user = None

        self._parse_url()
        self._parse_cookies()
        self._parse_body()
        self._load_session()
        self._attach_user()

    # =========================================================
    # URL Parsing
    # =========================================================

    def _parse_url(self):
        parsed = urllib.parse.urlparse(self.raw_path)
        self.path = parsed.path
        self.GET = {
            k: v[0] if len(v) == 1 else v
            for k, v in urllib.parse.parse_qs(parsed.query).items()
        }

    # =========================================================
    # Cookie Parsing
    # =========================================================

    def _parse_cookies(self):
        cookie_header = self.headers.get("Cookie")
        if not cookie_header:
            return

        simple_cookie = cookies.SimpleCookie()
        simple_cookie.load(cookie_header)

        for key, morsel in simple_cookie.items():
            self.COOKIES[key] = morsel.value

    # =========================================================
    # Body Parsing
    # =========================================================

    def _parse_body(self):
        if self.method not in ("POST", "PUT", "PATCH"):
            return

        content_type = self.headers.get("Content-Type", "")

        if "application/x-www-form-urlencoded" in content_type:
            parsed = urllib.parse.parse_qs(self.body.decode())
            self.POST = {
                k: v[0] if len(v) == 1 else v
                for k, v in parsed.items()
            }

        elif "application/json" in content_type:
            try:
                self.json = json.loads(self.body.decode())
            except json.JSONDecodeError:
                self.json = None

        elif "multipart/form-data" in content_type:
            # Simplified multipart parsing (basic)
            self._parse_multipart(content_type)

    def _parse_multipart(self, content_type):
        """
        Very minimal multipart form parser.
        Does not support file uploads fully.
        """
        boundary = content_type.split("boundary=")[-1]
        boundary = boundary.encode()

        parts = self.body.split(b"--" + boundary)

        for part in parts:
            if b"Content-Disposition" in part:
                headers, value = part.split(b"\r\n\r\n", 1)
                value = value.strip(b"\r\n--")

                header_lines = headers.decode(errors="ignore").split("\r\n")
                disposition = header_lines[0]

                if "name=" in disposition:
                    name = disposition.split('name="')[1].split('"')[0]
                    self.POST[name] = value.decode(errors="ignore")

    # =========================================================
    # Session Handling
    # =========================================================

    def _load_session(self):
        session_id = self.COOKIES.get(SESSION_COOKIE_NAME)

        if session_id:
            session_data = get_session(session_id)
            if session_data is not None:
                self.session = session_data
                self._session_id = session_id
                return

        # Create new session if not found
        session_id, session_data = create_session()
        self.session = session_data
        self._session_id = session_id
        self._new_session = True

    def save_session(self):
        if self._session_id:
            save_session(self._session_id, self.session)

    def get_session_cookie_header(self):
        if not self._new_session:
            return None

        return (
            f"{SESSION_COOKIE_NAME}={self._session_id}; "
            "HttpOnly; Path=/"
        )

    # =========================================================
    # User Handling
    # =========================================================

    def _attach_user(self):
        self.user = get_user_from_session(self)

    # =========================================================
    # Helpers
    # =========================================================

    def is_ajax(self):
        return self.headers.get("X-Requested-With") == "XMLHttpRequest"

    def get_host(self):
        return self.headers.get("Host")

    def get_header(self, key, default=None):
        return self.headers.get(key, default)

    def __repr__(self):
        return f"<Request {self.method} {self.path}>"