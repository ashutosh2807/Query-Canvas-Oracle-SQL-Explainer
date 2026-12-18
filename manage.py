#!/usr/bin/env python
"""Django's command-line entry point for QueryCanvas."""

import os
import sys
from pathlib import Path

from dotenv import load_dotenv


def main():
    load_dotenv(Path(__file__).resolve().parent / ".env")
    os.environ.setdefault("DJANGO_SETTINGS_MODULE", "querycanvas.settings")
    try:
        from django.core.management import execute_from_command_line
    except ImportError as exc:
        raise ImportError(
            "Django is not installed. Install the project dependencies from requirements.txt."
        ) from exc
    if len(sys.argv) >= 2 and sys.argv[1] == "runserver":
        has_address = any(not value.startswith("-") for value in sys.argv[2:])
        if not has_address:
            host = os.environ.get("HOST", "127.0.0.1")
            port = os.environ.get("PORT", "8000")
            sys.argv.insert(2, f"{host}:{port}")
    execute_from_command_line(sys.argv)


if __name__ == "__main__":
    main()
