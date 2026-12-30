"""Хранилище пароля администратора и управление сессиями веб-панели."""
import hashlib
import hmac
import json
import os
import secrets
import threading
import time

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
AUTH_FILE = os.path.join(HERE, "auth.json")
auth_lock = threading.Lock()
auth_sessions = {}
auth_failures = {}
AUTH_SESSION_TTL = 12 * 60 * 60
AUTH_PBKDF2_ROUNDS = 310000

def load_auth_config():
    try:
        with open(AUTH_FILE, encoding="utf-8") as f:
            value = json.load(f)
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}

def save_auth_config(value):
    tmp = AUTH_FILE + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(value, f, ensure_ascii=False)
        f.flush()
        os.fsync(f.fileno())
    os.chmod(tmp, 0o600)
    os.replace(tmp, AUTH_FILE)
    try:
        os.chmod(AUTH_FILE, 0o600)
    except OSError:
        pass

def password_hash(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, AUTH_PBKDF2_ROUNDS).hex()

def auth_status():
    return {"configured": bool(load_auth_config().get("password_hash"))}

def create_auth_session():
    token = secrets.token_urlsafe(32)
    now = time.time()
    with auth_lock:
        expired = [key for key, expiry in auth_sessions.items() if expiry <= now]
        for key in expired:
            auth_sessions.pop(key, None)
        auth_sessions[token] = now + AUTH_SESSION_TTL
    return token

def valid_auth_token(token):
    if not isinstance(token, str) or not token or len(token) > 256:
        return False
    now = time.time()
    with auth_lock:
        expiry = auth_sessions.get(token)
        if expiry is None:
            return False
        if expiry <= now:
            auth_sessions.pop(token, None)
            return False
        auth_sessions[token] = now + AUTH_SESSION_TTL
        return True

def revoke_auth_token(token):
    with auth_lock:
        auth_sessions.pop(str(token or ""), None)

def auth_public_post(path, payload, client_ip):
    now = time.time()
    with auth_lock:
        failures = [stamp for stamp in auth_failures.get(client_ip, []) if now - stamp < 900]
        auth_failures[client_ip] = failures
        if len(failures) >= 5:
            raise PermissionError("Слишком много попыток. Повторите вход через 15 минут.")
    if path == "/api/auth/setup":
        password = payload.get("password", "")
        if not isinstance(password, str) or len(password) < 10 or len(password) > 1024:
            raise ValueError("Пароль должен содержать от 10 до 1024 символов")
        with auth_lock:
            if load_auth_config().get("password_hash"):
                raise PermissionError("Пароль администратора уже настроен. Используйте форму входа.")
            salt = secrets.token_bytes(16)
            save_auth_config({"salt": salt.hex(), "password_hash": password_hash(password, salt),
                              "rounds": AUTH_PBKDF2_ROUNDS, "created_at": int(now)})
        return {"ok": True, "token": create_auth_session()}
    if path == "/api/auth/login":
        password = payload.get("password", "")
        if not isinstance(password, str) or len(password) > 1024:
            password = ""
        config = load_auth_config()
        try:
            salt = bytes.fromhex(config.get("salt", ""))
            rounds = int(config.get("rounds", AUTH_PBKDF2_ROUNDS))
            expected = str(config.get("password_hash", ""))
            actual = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds).hex()
            valid = bool(expected) and hmac.compare_digest(actual, expected)
        except (ValueError, TypeError):
            valid = False
        if not valid:
            with auth_lock:
                auth_failures.setdefault(client_ip, []).append(now)
            raise PermissionError("Неверный пароль")
        with auth_lock:
            auth_failures.pop(client_ip, None)
        return {"ok": True, "token": create_auth_session()}
    if path == "/api/auth/logout":
        revoke_auth_token(payload.get("token", ""))
        return {"ok": True}
    return None
