"""Хранилище реквизитов информационных баз."""
import json
import os
import threading

from manager.utils.validation import NAME_RE

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
BASE_CREDENTIALS_FILE = os.path.join(HERE, "base_credentials.json")
base_credentials_lock = threading.Lock()

def load_base_credentials():
    try:
        with open(BASE_CREDENTIALS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def get_base_credentials(name):
    if not NAME_RE.fullmatch(str(name or "")):
        return {}
    with base_credentials_lock:
        item = load_base_credentials().get(name, {})
    return item if isinstance(item, dict) else {}


def effective_base_credentials(name, username="", password=""):
    """Явно переданные реквизиты имеют приоритет; пустые дополняются настройками базы."""
    defaults = get_base_credentials(name)
    return (str(username or "").strip() or str(defaults.get("username") or "").strip(),
            str(password or "") or str(defaults.get("password") or ""))


def save_base_credentials(name, username, password="", clear_password=False,
                         db_username="", db_password="", clear_db_password=False):
    name = str(name or "").strip()
    username = str(username or "").strip()
    password = str(password or "")
    db_username = str(db_username or "").strip()
    db_password = str(db_password or "")
    if not NAME_RE.fullmatch(name):
        raise ValueError("недопустимое имя информационной базы")
    if len(username) > 128 or len(password) > 1024 or len(db_username) > 128 or len(db_password) > 1024:
        raise ValueError("логин или пароль слишком длинный")
    if any(ord(ch) < 32 for ch in username + password + db_username + db_password):
        raise ValueError("логин и пароль не должны содержать управляющие символы")
    if db_username and not NAME_RE.fullmatch(db_username):
        raise ValueError("недопустимое имя пользователя PostgreSQL")
    with base_credentials_lock:
        data = load_base_credentials()
        previous = data.get(name, {})
        if not isinstance(previous, dict):
            previous = {}
        saved_password = "" if clear_password else (password or str(previous.get("password") or ""))
        saved_db_password = "" if clear_db_password else (db_password or str(previous.get("db_password") or ""))
        if username or saved_password or db_username or saved_db_password:
            data[name] = {"username": username, "password": saved_password,
                          "db_username": db_username, "db_password": saved_db_password}
        else:
            data.pop(name, None)
        tmp = BASE_CREDENTIALS_FILE + ".tmp"
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
        os.chmod(tmp, 0o600)
        os.replace(tmp, BASE_CREDENTIALS_FILE)
    return {"ok": True, "name": name, "username": username,
            "has_password": bool(saved_password), "db_username": db_username,
            "has_db_password": bool(saved_db_password)}
