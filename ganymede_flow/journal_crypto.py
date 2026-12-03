"""Encrypting what a journal holds (docs/journal.md § Encryption).

With a key (the environment variable GANYMEDE_JOURNAL_KEY, or the one `[run] journal_key_env` names), every
content value the journal writes is sealed with AES-256-GCM: a run's arguments, source, result and error, and each
step's input, output, error, conversation checkpoint and tool result. Run ids, flow names, statuses, step names,
token counts and times stay readable, so runs can be listed without the key.

A sealed value is text:  gmd-enc1:<base64url(12-byte nonce + ciphertext + tag)>
and is bound to where it sits (run, step, column) as associated data, so it cannot be moved to another run, step
or column without failing to open. A value without the prefix is plain: journals written before a key was set
stay readable, and `gmd journal encrypt` seals them.

Hashes kept for replay (`input_hash`, `source_hash`) would let someone guess short values (a "yes" or a small
number) by hashing candidates, so with a key they are keyed too: `hmac-sha256:<hex>`.

Encryption uses the `cryptography` package: `pip install "ganymede-flow[encrypt]"`. Without a key it is never
imported.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
from typing import Optional

from .errors import GanymedeError

PREFIX = "gmd-enc1:"
HMAC_PREFIX = "hmac-sha256:"
DEFAULT_KEY_ENV = "GANYMEDE_JOURNAL_KEY"
MIN_KEY_LENGTH = 32


class JournalKeyError(GanymedeError):
    """The journal key is missing, too short, wrong for what is stored, or encryption is not installed."""


def new_key() -> str:
    """A fresh random key (256 bits), as `gmd journal keygen` prints it."""
    return secrets.token_urlsafe(32)


def key_from_env(name: Optional[str] = None) -> Optional[str]:
    return os.environ.get(name or DEFAULT_KEY_ENV) or None


def is_sealed(value) -> bool:
    return isinstance(value, str) and value.startswith(PREFIX)


class Sealer:
    def __init__(self, key: str, env_name: str = DEFAULT_KEY_ENV):
        if len(key) < MIN_KEY_LENGTH:
            raise JournalKeyError(f"the journal key in {env_name} is {len(key)} characters long; it must be at least "
                                  f"{MIN_KEY_LENGTH}. Make one with `gmd journal keygen`.")
        try:
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM
        except ImportError:
            raise JournalKeyError(f"{env_name} is set, but journal encryption is not installed: "
                                  f'pip install "ganymede-flow[encrypt]"') from None
        secret = key.encode("utf-8")
        self._aes = AESGCM(hashlib.sha256(b"ganymede journal encryption v1\0" + secret).digest())
        self._mac = hashlib.sha256(b"ganymede journal hashing v1\0" + secret).digest()
        self.env_name = env_name

    def same_key(self, other: Optional["Sealer"]) -> bool:
        return other is not None and hmac.compare_digest(self._mac, other._mac)

    def seal(self, text: Optional[str], where: str) -> Optional[str]:
        if text is None or is_sealed(text):
            return text
        nonce = os.urandom(12)
        box = self._aes.encrypt(nonce, text.encode("utf-8"), where.encode("utf-8"))
        return PREFIX + base64.urlsafe_b64encode(nonce + box).decode("ascii")

    def open(self, value: str, where: str) -> str:
        from cryptography.exceptions import InvalidTag
        try:
            raw = base64.urlsafe_b64decode(value[len(PREFIX):].encode("ascii"))
            return self._aes.decrypt(raw[:12], raw[12:], where.encode("utf-8")).decode("utf-8")
        except (InvalidTag, ValueError):
            raise JournalKeyError(f"cannot decrypt {where.split('|')[0]}: it was encrypted with a different key "
                                  f"than the one in {self.env_name}, or the journal was changed") from None

    def keyed_hash(self, h: Optional[str]) -> Optional[str]:
        """`sha256:...` -> `hmac-sha256:...` (already keyed values and None pass through)."""
        if h is None or h.startswith(HMAC_PREFIX):
            return h
        return HMAC_PREFIX + hmac.new(self._mac, h.encode("utf-8"), hashlib.sha256).hexdigest()

    def same_hash(self, stored: Optional[str], h: str) -> bool:
        return hmac.compare_digest(stored or "", self.keyed_hash(h) if (stored or "").startswith(HMAC_PREFIX) else h)


def no_key_error(run_id: str, env_name: str = DEFAULT_KEY_ENV) -> JournalKeyError:
    return JournalKeyError(f"run `{run_id}` is encrypted; set {env_name} to the key it was written with to read or "
                           f"resume it")
