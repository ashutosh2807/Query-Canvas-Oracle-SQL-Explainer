"""Django settings for QueryCanvas."""

import os
import secrets
from pathlib import Path
from urllib.parse import unquote, urlparse

from dotenv import load_dotenv

from django.conf.global_settings import PASSWORD_HASHERS as DEFAULT_PASSWORD_HASHERS
from django.core.exceptions import ImproperlyConfigured


BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

DEBUG = os.environ.get("DEBUG", "false").strip().lower() in {"1", "true", "yes", "on"}
SECRET_KEY = os.environ.get("SECRET_KEY")
if not SECRET_KEY:
    if not DEBUG:
        raise ImproperlyConfigured("Set SECRET_KEY in the environment before starting QueryCanvas.")
    SECRET_KEY = secrets.token_urlsafe(48)

ALLOWED_HOSTS = [
    host.strip()
    for host in os.environ.get("ALLOWED_HOSTS", "127.0.0.1,localhost").split(",")
    if host.strip()
]

INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "querycanvas.apps.QueryCanvasConfig",
    "organization.apps.OrganizationConfig",
    "drive.apps.DriveConfig",
    "etl.apps.EtlConfig",
    "data_desk",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "drive.middleware.DriveUploadLimitsMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]

ROOT_URLCONF = "querycanvas.urls"

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.debug",
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "querycanvas.context_processors.application_sections",
            ],
        },
    },
]

WSGI_APPLICATION = "querycanvas.wsgi.application"
ASGI_APPLICATION = "querycanvas.asgi.application"


def database_settings():
    """Use the configured SQLite URL or the project-local SQLite database."""
    database_url = os.environ.get("DATABASE_URL", "").strip()
    options = {"timeout": 30, "transaction_mode": "IMMEDIATE"}
    if not database_url:
        return {"ENGINE": "django.db.backends.sqlite3", "NAME": BASE_DIR / "db.sqlite3", "OPTIONS": options}

    parsed = urlparse(database_url)
    if parsed.scheme != "sqlite":
        raise ImproperlyConfigured(
            "QueryCanvas expects a SQLite DATABASE_URL. Configure a Django database backend "
            "before using another database scheme."
        )

    database_path = unquote(parsed.path or parsed.netloc)
    if database_path in {"", ":memory:", "/:memory:"}:
        database_name = ":memory:"
    else:
        if database_path.startswith("/") and len(database_path) > 2 and database_path[2] == ":":
            database_path = database_path[1:]
        path = Path(database_path)
        if not path.is_absolute():
            path = BASE_DIR / path
        path.parent.mkdir(parents=True, exist_ok=True)
        database_name = path
    return {"ENGINE": "django.db.backends.sqlite3", "NAME": database_name, "OPTIONS": options}


DATABASES = {"default": database_settings()}

AUTH_PASSWORD_VALIDATORS = [
    {"NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"},
    {"NAME": "django.contrib.auth.password_validation.MinimumLengthValidator"},
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
PASSWORD_HASHERS = [
    *DEFAULT_PASSWORD_HASHERS,
    "querycanvas.hashers.LegacyPBKDF2PasswordHasher",
]
LOGIN_URL = "login"
LOGIN_REDIRECT_URL = "dashboard"
LOGOUT_REDIRECT_URL = "home"

LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Kolkata"
USE_I18N = True
USE_TZ = True
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
ETL_ARTIFACT_ROOT = Path(os.environ.get("ETL_ARTIFACT_ROOT", BASE_DIR / ".querycanvas-etl")).expanduser().resolve()
for public_root in (BASE_DIR / "static", BASE_DIR / "staticfiles"):
    if ETL_ARTIFACT_ROOT.is_relative_to(public_root.resolve()):
        raise ImproperlyConfigured("ETL_ARTIFACT_ROOT must be outside public static directories.")

STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"

DRIVE_STORAGE_ROOT = Path(os.environ.get("DRIVE_STORAGE_ROOT", BASE_DIR / ".querycanvas-drive")).expanduser()
if not DRIVE_STORAGE_ROOT.is_absolute():
    DRIVE_STORAGE_ROOT = BASE_DIR / DRIVE_STORAGE_ROOT
DRIVE_STORAGE_ROOT = DRIVE_STORAGE_ROOT.resolve()
# Microsoft Store Python redirects LocalAppData into a per-installation cache.
# A profile directory keeps recovery files accessible across interpreter upgrades.
DRIVE_RECOVERY_ROOT = Path(
    os.environ.get("DRIVE_RECOVERY_ROOT") or Path.home() / ".querycanvas" / "drive-recovery"
).expanduser()
if not DRIVE_RECOVERY_ROOT.is_absolute():
    raise ImproperlyConfigured("DRIVE_RECOVERY_ROOT must be an absolute private path.")
DRIVE_RECOVERY_ROOT = DRIVE_RECOVERY_ROOT.resolve()
for other_root in (DRIVE_STORAGE_ROOT, ETL_ARTIFACT_ROOT, *STATICFILES_DIRS, STATIC_ROOT):
    other_root = other_root.resolve()
    if DRIVE_RECOVERY_ROOT.is_relative_to(other_root) or other_root.is_relative_to(DRIVE_RECOVERY_ROOT):
        raise ImproperlyConfigured("Keep DRIVE_RECOVERY_ROOT separate from Drive, ETL and static directories.")
for public_root in (*STATICFILES_DIRS, STATIC_ROOT):
    public_root = public_root.resolve()
    if DRIVE_STORAGE_ROOT.is_relative_to(public_root) or public_root.is_relative_to(DRIVE_STORAGE_ROOT):
        raise ImproperlyConfigured("DRIVE_STORAGE_ROOT must be separate from public static directories.")
DRIVE_DEFAULT_QUOTA_BYTES = int(os.environ.get("DRIVE_DEFAULT_QUOTA_BYTES", 5 * 1024 ** 3))
if DRIVE_DEFAULT_QUOTA_BYTES < 0:
    raise ImproperlyConfigured("DRIVE_DEFAULT_QUOTA_BYTES must be zero or greater.")
# Allow JSON encoding overhead for editor saves. Multipart files are streamed.
DRIVE_TEXT_MAX_BYTES = 8 * 1024 ** 2
DATA_UPLOAD_MAX_MEMORY_SIZE = 16 * 1024 ** 2
DRIVE_AV_ENGINE = os.environ.get("DRIVE_AV_ENGINE", "auto").strip().lower()
DRIVE_AV_EXECUTABLE = os.environ.get("DRIVE_AV_EXECUTABLE", "").strip()
DRIVE_AV_TIMEOUT = int(os.environ.get("DRIVE_AV_TIMEOUT", "120"))
DRIVE_MAX_UPLOAD_BYTES = int(os.environ.get("DRIVE_MAX_UPLOAD_BYTES", 100 * 1024 ** 2))
DRIVE_MAX_UPLOAD_BATCH_BYTES = int(os.environ.get("DRIVE_MAX_UPLOAD_BATCH_BYTES", 250 * 1024 ** 2))
if DRIVE_AV_ENGINE not in {"auto", "clamav", "defender"} or DRIVE_AV_TIMEOUT <= 0:
    raise ImproperlyConfigured("Set DRIVE_AV_ENGINE to auto, clamav, or defender and use a positive scan timeout.")
if not 0 < DRIVE_MAX_UPLOAD_BYTES <= DRIVE_MAX_UPLOAD_BATCH_BYTES:
    raise ImproperlyConfigured("Set positive Drive upload limits with the batch limit at least as large as the file limit.")

SESSION_COOKIE_NAME = os.environ.get("SESSION_COOKIE_NAME", "sessionid")
CSRF_COOKIE_NAME = os.environ.get("CSRF_COOKIE_NAME", "csrftoken")
SESSION_COOKIE_AGE = int(os.environ.get("SESSION_EXPIRY_SECONDS", "3600"))
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_CONTENT_TYPE_NOSNIFF = True
X_FRAME_OPTIONS = "DENY"
