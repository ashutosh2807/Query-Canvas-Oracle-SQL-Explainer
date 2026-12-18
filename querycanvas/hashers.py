"""Compatibility for accounts imported from the previous server."""

import base64
import binascii
import hashlib
import secrets

from django.contrib.auth.hashers import BasePasswordHasher, mask_hash
from django.utils.crypto import constant_time_compare
from django.utils.translation import gettext_noop as _


class LegacyPBKDF2PasswordHasher(BasePasswordHasher):
    """Verify the old 16-byte salt followed by a 32-byte SHA-256 digest."""

    algorithm = "legacy_pbkdf2_sha256"
    iterations = 100_000

    @classmethod
    def from_legacy_hash(cls, legacy_hash):
        if not isinstance(legacy_hash, str):
            raise ValueError("Invalid legacy password hash.")
        try:
            decoded = base64.b64decode(legacy_hash, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise ValueError("Invalid legacy password hash.") from exc
        if len(decoded) != 48:
            raise ValueError("Invalid legacy password hash.")
        return f"{cls.algorithm}${base64.b64encode(decoded).decode('ascii')}"

    def salt(self):
        return base64.b64encode(secrets.token_bytes(16)).decode("ascii")

    def encode(self, password, salt):
        self._check_encode_args(password, salt)
        salt_bytes = base64.b64decode(salt, validate=True)
        if len(salt_bytes) != 16:
            raise ValueError("Invalid legacy salt.")
        digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt_bytes, self.iterations)
        payload = base64.b64encode(salt_bytes + digest).decode("ascii")
        return f"{self.algorithm}${payload}"

    def decode(self, encoded):
        algorithm, payload = encoded.split("$", 1)
        if algorithm != self.algorithm:
            raise ValueError("Invalid legacy password algorithm.")
        decoded = base64.b64decode(payload, validate=True)
        if len(decoded) != 48:
            raise ValueError("Invalid legacy password hash.")
        return {
            "algorithm": algorithm,
            "salt": base64.b64encode(decoded[:16]).decode("ascii"),
            "hash": base64.b64encode(decoded[16:]).decode("ascii"),
            "iterations": self.iterations,
        }

    def verify(self, password, encoded):
        try:
            decoded = self.decode(encoded)
        except ValueError:
            return False
        return constant_time_compare(encoded, self.encode(password, decoded["salt"]))

    def safe_summary(self, encoded):
        decoded = self.decode(encoded)
        return {
            _("algorithm"): decoded["algorithm"],
            _("iterations"): decoded["iterations"],
            _("salt"): mask_hash(decoded["salt"]),
            _("hash"): mask_hash(decoded["hash"]),
        }
