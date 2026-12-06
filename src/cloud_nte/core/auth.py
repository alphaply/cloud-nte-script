import hashlib
import hmac
import json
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


def password_record(password: str) -> dict:
    salt = secrets.token_bytes(16)
    return {"salt": salt.hex(), "password_hash": hashlib.scrypt(
        password.encode(), salt=salt, n=16384, r=8, p=1,
    ).hex()}


class Auth:
    def __init__(self, data_dir: Path, *, enabled: bool | None = None,
                 password: str | None = None, token: str | None = None):
        self.data_dir = data_dir
        self.environment_credentials = password is not None or token is not None
        self.override = True if enabled is None and self.environment_credentials else enabled
        self.path = data_dir / ".access.json"
        self.config = json.loads(self.path.read_text("utf-8")) if self.path.exists() else {}
        self.enabled = self.override if self.override is not None else self.config.get("enabled", False)
        self.generation = self.config.get("generation", "legacy")
        self.token_hash = self.signer = None
        self.environment_password = self.environment_token_hash = None
        self.attempts: dict[str, list[float]] = {}
        if not self.enabled:
            return
        if self.environment_credentials:
            if password is not None:
                self.environment_password = password_record(password)
            if token is not None:
                self.environment_token_hash = hashlib.sha256(token.encode()).digest()
            secret = private_secret(data_dir / ".session-secret")
            self.signer = URLSafeTimedSerializer(secret)
            # Changing either startup credential invalidates existing admin cookies.
            binding = "environment-auth:" + json.dumps([password, token])
            self.generation = hmac.new(secret.encode(), binding.encode(), hashlib.sha256).hexdigest()
        elif "password_hash" not in self.config:
            generated = private_secret(data_dir / "admin-token")
            self.token_hash = hashlib.sha256(generated.encode()).digest()
        self.serializer()

    def serializer(self):
        if self.signer is None:
            self.signer = URLSafeTimedSerializer(private_secret(self.data_dir / ".session-secret"))
        return self.signer

    def session(self):
        return self.serializer().dumps({"role": "admin", "generation": self.generation})

    def configure(self, enabled: bool, password: str | None = None):
        if self.environment_credentials:
            raise ValueError("访问凭据由启动环境变量指定，请在部署配置中修改")
        if self.override is not None and enabled != self.override:
            raise ValueError("访问开关由启动参数或环境变量指定，请移除该覆盖后在界面设置")
        config = dict(self.config)
        if password is not None:
            if not 8 <= len(password) <= 256:
                raise ValueError("新口令需为 8–256 个字符")
            config.update(password_record(password))
        if enabled and "password_hash" not in config and self.token_hash is None:
            raise ValueError("开启访问口令时请设置新口令")
        config.update(enabled=enabled, generation=secrets.token_hex(16))
        temporary = self.path.with_suffix(".tmp")
        fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(config, stream)
        os.replace(temporary, self.path)
        self.config, self.enabled, self.generation = config, enabled, config["generation"]

    def login(self, token: str, peer: str) -> str | None:
        if not self.enabled:
            return None
        now = time.monotonic()
        recent = [stamp for stamp in self.attempts.get(peer, []) if now - stamp < 60]
        if len(recent) >= 10:
            return None
        recent.append(now)
        self.attempts[peer] = recent
        password = self.environment_password if self.environment_credentials else self.config
        matched = self.matches_token(token, self.environment_token_hash)
        if not matched and password and "password_hash" in password:
            candidate = hashlib.scrypt(token.encode(), salt=bytes.fromhex(password["salt"]),
                                       n=16384, r=8, p=1)
            matched = hmac.compare_digest(candidate, bytes.fromhex(password["password_hash"]))
        elif not matched:
            matched = self.matches_token(token, self.token_hash)
        if not matched:
            return None
        self.attempts.pop(peer, None)
        return self.session()

    @staticmethod
    def matches_token(token: str, expected: bytes | None) -> bool:
        return expected is not None and hmac.compare_digest(hashlib.sha256(token.encode()).digest(), expected)

    def valid_bearer(self, authorization: str) -> bool:
        scheme, _, token = authorization.partition(" ")
        return scheme.lower() == "bearer" and self.matches_token(token, self.environment_token_hash)

    def valid(self, cookie: str | None) -> bool:
        if not self.enabled:
            return True
        if not cookie:
            return False
        try:
            return self.serializer().loads(cookie, max_age=12 * 3600) == {
                "role": "admin", "generation": self.generation,
            }
        except (BadSignature, SignatureExpired):
            return False
