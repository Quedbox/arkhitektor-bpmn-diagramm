"""Authenticated encryption of application payloads, separate key file."""

import hashlib
import hmac
import json
import os
import secrets
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM


class Vault:
    def __init__(self, key_path=None, existing=False):
        path = Path(
            key_path
            or os.getenv(
                "DATA_ENCRYPTION_KEY_FILE",
                str(Path(__file__).resolve().parents[1] / ".secrets" / "portfolio.key"),
            )
        )
        if not path.exists():
            if existing:
                raise RuntimeError("ENCRYPTION_KEY_MISSING")
            path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
            temporary = path.with_name(path.name + "." + secrets.token_hex(8))
            try:
                fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "wb") as output:
                    output.write(AESGCM.generate_key(bit_length=256))
                    output.flush()
                    os.fsync(output.fileno())
                try:
                    os.link(temporary, path)
                except FileExistsError:
                    pass
            finally:
                temporary.unlink(missing_ok=True)
        key = path.read_bytes()
        if len(key) != 32:
            raise RuntimeError("ENCRYPTION_KEY_INVALID")
        self.aes = AESGCM(key)
        self.index_key = hashlib.sha256(key + b"index").digest()

    def digest(self, value):
        return hmac.new(self.index_key, value.encode(), hashlib.sha256).hexdigest()

    def encrypt(self, value, aad):
        nonce = os.urandom(12)
        return nonce + self.aes.encrypt(
            nonce, json.dumps(value, ensure_ascii=False).encode(), aad.encode()
        )

    def decrypt(self, data, aad):
        try:
            return json.loads(self.aes.decrypt(data[:12], data[12:], aad.encode()))
        except Exception:
            raise RuntimeError("ENCRYPTED_PAYLOAD_INVALID") from None
