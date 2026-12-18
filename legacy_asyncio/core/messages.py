"""
Mini Django - Messages Framework
================================

Provides session-based flash messages.

Features:
- Message levels
- Auto-clear after read
- Template-ready structure
- Middleware integration
"""

# =========================================================
# Constants
# =========================================================

MESSAGE_SESSION_KEY = "_messages"

INFO = "info"
SUCCESS = "success"
WARNING = "warning"
ERROR = "error"


# =========================================================
# Message Class
# =========================================================

class Message:
    """
    Represents a single flash message.
    """

    def __init__(self, level, text):
        self.level = level
        self.text = text

    def __repr__(self):
        return f"<Message level={self.level} text={self.text}>"

    def to_dict(self):
        return {
            "level": self.level,
            "text": self.text
        }


# =========================================================
# Internal Helpers
# =========================================================

def _get_storage(request):
    return request.session.setdefault(MESSAGE_SESSION_KEY, [])


def _store_messages(request, messages):
    request.session[MESSAGE_SESSION_KEY] = messages


# =========================================================
# Public API
# =========================================================

def add_message(request, level, text):
    """
    Add a message to session.
    """
    storage = _get_storage(request)
    message = Message(level, text)
    storage.append(message.to_dict())
    _store_messages(request, storage)


def info(request, text):
    add_message(request, INFO, text)


def success(request, text):
    add_message(request, SUCCESS, text)


def warning(request, text):
    add_message(request, WARNING, text)


def error(request, text):
    add_message(request, ERROR, text)


def get_messages(request):
    """
    Retrieve and clear messages.
    """

    storage = request.session.get(MESSAGE_SESSION_KEY, [])

    # Clear after retrieval (flash behavior)
    request.session[MESSAGE_SESSION_KEY] = []

    return storage