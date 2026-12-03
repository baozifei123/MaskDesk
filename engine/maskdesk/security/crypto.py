from __future__ import annotations

import base64
import ctypes
import ctypes.wintypes
import os
import sys
from pathlib import Path
from typing import Optional

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC


class InvalidPasswordError(ValueError):
    """Raised when decryption fails due to wrong key/password or tampered data."""


class _DataBlob(ctypes.Structure):
    _fields_ = [
        ("cbData", ctypes.wintypes.DWORD),
        ("pbData", ctypes.POINTER(ctypes.c_char)),
    ]


def _dpapi_protect(raw: bytes) -> bytes:
    """Encrypt bytes using Windows DPAPI bound to the current Windows user."""
    if sys.platform != "win32":
        return raw
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_buf = ctypes.create_string_buffer(raw, len(raw))
    in_blob = _DataBlob(len(raw), in_buf)
    out_blob = _DataBlob()
    if not crypt32.CryptProtectData(
        ctypes.byref(in_blob),
        "MaskDeskLocalKey",
        None,
        None,
        None,
        0,
        ctypes.byref(out_blob),
    ):
        raise OSError("Windows DPAPI CryptProtectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def _dpapi_unprotect(blob: bytes) -> bytes:
    """Decrypt bytes previously protected by Windows DPAPI."""
    if sys.platform != "win32":
        return blob
    crypt32 = ctypes.windll.crypt32
    kernel32 = ctypes.windll.kernel32
    in_buf = ctypes.create_string_buffer(blob, len(blob))
    in_blob = _DataBlob(len(blob), in_buf)
    out_blob = _DataBlob()
    if not crypt32.CryptUnprotectData(
        ctypes.byref(in_blob),
        None,
        None,
        None,
        None,
        0,
        ctypes.byref(out_blob),
    ):
        raise InvalidPasswordError("Windows DPAPI CryptUnprotectData failed")
    try:
        return ctypes.string_at(out_blob.pbData, out_blob.cbData)
    finally:
        kernel32.LocalFree(out_blob.pbData)


def protect_machine_key_blob(key: bytes) -> str:
    """Wrap a 32-byte key using Windows DPAPI and encode as base64 string for storage inside SQLite."""
    if sys.platform == "win32":
        raw = b"DPAPI:" + _dpapi_protect(key)
    else:
        raw = b"RAW:" + key
    return base64.b64encode(raw).decode("ascii")


def unprotect_machine_key_blob(encoded: str) -> bytes:
    """Unwrap a base64-encoded DPAPI machine key blob."""
    try:
        raw = base64.b64decode(encoded)
    except ValueError as exc:
        raise InvalidPasswordError("Corrupted machine key blob") from exc
    if raw.startswith(b"DPAPI:"):
        return _dpapi_unprotect(raw[6:])
    if raw.startswith(b"RAW:"):
        return raw[4:]
    raise InvalidPasswordError("Corrupted machine key blob")


def load_or_create_machine_key(key_path: Path) -> bytes:
    """Load or generate a 256-bit machine-local key protected by Windows DPAPI."""
    key_path.parent.mkdir(parents=True, exist_ok=True)
    if key_path.exists():
        raw = key_path.read_bytes()
        if raw.startswith(b"DPAPI:"):
            return _dpapi_unprotect(raw[6:])
        if raw.startswith(b"RAW:"):
            return raw[4:]
        raise InvalidPasswordError("Corrupted local key file")

    key = os.urandom(32)
    if sys.platform == "win32":
        protected = b"DPAPI:" + _dpapi_protect(key)
    else:
        protected = b"RAW:" + key
    key_path.write_bytes(protected)
    return key


def derive_key_from_password(password: str, salt: bytes, iterations: int = 200_000) -> bytes:
    kdf = PBKDF2HMAC(
        algorithm=hashes.SHA256(),
        length=32,
        salt=salt,
        iterations=iterations,
    )
    return kdf.derive(password.encode("utf-8"))


class CryptoBox:
    """AES-256-GCM authenticated encryption box for sensitive workspace records."""

    PREFIX = "v1:"

    def __init__(self, key: bytes) -> None:
        if len(key) != 32:
            raise ValueError("AES-256 key must be exactly 32 bytes")
        self._aes = AESGCM(key)

    @classmethod
    def from_password(cls, password: str, salt: bytes) -> "CryptoBox":
        return cls(derive_key_from_password(password, salt))

    def encrypt_str(self, plaintext: str, aad: Optional[bytes] = None) -> str:
        nonce = os.urandom(12)
        ciphertext = self._aes.encrypt(nonce, plaintext.encode("utf-8"), aad)
        encoded = base64.b64encode(nonce + ciphertext).decode("ascii")
        return f"{self.PREFIX}{encoded}"

    def decrypt_str(self, token: str, aad: Optional[bytes] = None) -> str:
        if not token.startswith(self.PREFIX):
            raise InvalidPasswordError("Unsupported ciphertext format")
        try:
            raw = base64.b64decode(token[len(self.PREFIX) :])
            nonce, ciphertext = raw[:12], raw[12:]
            plaintext = self._aes.decrypt(nonce, ciphertext, aad)
            return plaintext.decode("utf-8")
        except (InvalidTag, ValueError) as exc:
            raise InvalidPasswordError("Decryption failed: wrong key or corrupted data") from exc
