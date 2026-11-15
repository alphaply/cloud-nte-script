import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path

from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer

COOKIE = "cloud_nte_session"


def private_secret(path: Path) -> str:
    if not path.exists():
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as stream:
                stream.write(secrets.token_urlsafe(32))
        except FileExistsError:
            pass
    return path.read_text(encoding="utf-8").strip()


class Auth:
    def __init__(self, data_dir: Path, *, enabled: bool = True):
        self.enabled = enabled
        self.token_hash = self.signer = None
        self.attempts: dict[str, list[float]] = {}
        if not enabled:
            return
        token = private_secret(data_dir / "admin-token")
        self.token_hash = hashlib.sha256(token.encode()).digest()
        self.signer = URLSafeTimedSerializer(private_secret(data_dir / ".session-secret"))

    def login(self, token: str, peer: str) -> str | None:
        if not self.enabled:
            return None
        now = time.monotonic()
        recent = [stamp for stamp in self.attempts.get(peer, []) if now - stamp < 60]
        if len(recent) >= 10:
            return None
        recent.append(now)
        self.attempts[peer] = recent
        if not hmac.compare_digest(hashlib.sha256(token.encode()).digest(), self.token_hash):
            return None
        self.attempts.pop(peer, None)
        return self.signer.dumps({"role": "admin"})

    def valid(self, cookie: str | None) -> bool:
        if not self.enabled:
            return True
        if not cookie:
            return False
        try:
            return self.signer.loads(cookie, max_age=12 * 3600) == {"role": "admin"}
        except (BadSignature, SignatureExpired):
            return False
