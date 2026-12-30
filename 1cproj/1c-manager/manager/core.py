#!/usr/bin/env python3
"""Менеджер контейнеров 1С: веб-панель для локальной сети (только стандартная библиотека Python).
Слушает LAN-адрес сервера, требует случайный токен и выполняет лишь заранее заданные действия."""
import argparse, hashlib, hmac, json, os, re, secrets, shlex, shutil, signal, socket, subprocess, sys, tempfile, threading, time, webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse, parse_qs, quote, urlencode
from urllib.request import Request, urlopen

from manager.data.auth import auth_public_post, auth_status, revoke_auth_token, valid_auth_token
from manager.services.docker import configure as configure_docker, detect_docker, dk
from manager.utils.validation import MEM_RE, NAME_RE, UUID_RE

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
cfg = {}
jobs, jobs_lock = {}, threading.Lock()

CONTAINERS = {"onec-server", "onec-postgres"}

RAC_PRE = ('R=/opt/1cv8/current/rac; '
           "C=$($R cluster list 2>&1 | awk '/^cluster/{print $3; exit}'); "
           '[ -n "$C" ] || { echo "кластер 1С не найден (сервер запущен? RAS на 1545?)" >&2; exit 3; }; ')
RAC = {
    "infobases": RAC_PRE + '$R infobase summary list --cluster=$C',
    "sessions": RAC_PRE + '$R session list --cluster=$C',
    "create": RAC_PRE + ('$R infobase create --cluster=$C --name="$1" --dbms=PostgreSQL --db-server=postgres '
                         '--db-name="$2" --db-user="$3" --db-pwd="$4" --locale=ru --create-database'),
    "drop": RAC_PRE + '$R infobase drop --cluster=$C --infobase="$1" --infobase-user="$2" --infobase-pwd="$3" ${4:+"$4"}',
    "kill": RAC_PRE + '$R session terminate --cluster=$C --session="$1"',
    "kill_many": RAC_PRE + 'for S in "$@"; do $R session terminate --cluster=$C --session="$S" || exit $?; done',
}


# ---------------- docker ----------------
# ---------------- hourly container history ----------------
container_history_lock = threading.Lock()
CONTAINER_HISTORY_FILE = os.path.join(HERE, "container_stats_history.json")
BASE_DESCRIPTIONS_FILE = os.path.join(HERE, "base_descriptions.json")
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


def infobase_name_by_id(infobase_id):
    if not UUID_RE.fullmatch(str(infobase_id or "")):
        return ""
    result = dk("exec", "onec-server", "bash", "-c", RAC["infobases"])
    if result.returncode:
        return ""
    item = next((x for x in parse_rac(result.stdout) if x.get("infobase") == infobase_id), {})
    return item.get("name") or item.get("Name") or ""


def effective_credentials_for_id(infobase_id, username="", password=""):
    name = infobase_name_by_id(infobase_id)
    return effective_base_credentials(name, username, password), name


def load_base_descriptions():
    try:
        with open(BASE_DESCRIPTIONS_FILE, encoding="utf-8") as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_base_description(name, description):
    name = str(name or "").strip()
    description = str(description or "").strip()
    if not NAME_RE.fullmatch(name):
        raise ValueError("недопустимое имя информационной базы")
    if len(description) > 1000 or any(ord(ch) < 32 and ch not in "\n\t" for ch in description):
        raise ValueError("описание должно быть не длиннее 1000 символов и не содержать управляющих символов")
    data = load_base_descriptions()
    if description:
        data[name] = description
    else:
        data.pop(name, None)
    tmp = BASE_DESCRIPTIONS_FILE + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    os.replace(tmp, BASE_DESCRIPTIONS_FILE)
    return {"ok": True, "name": name}


def collect_container_stats():
    r = dk("stats", "--no-stream", "--format",
           "{{.Name}}|{{.CPUPerc}}|{{.MemUsage}}|{{.MemPerc}}|{{.NetIO}}|{{.BlockIO}}")
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout).strip() or "не удалось получить статистику контейнеров")

    def percent(value):
        try:
            return float(value.strip().rstrip("%"))
        except (TypeError, ValueError):
            return None

    items = []
    for line in r.stdout.splitlines():
        parts = line.split("|")
        if len(parts) != 6 or parts[0] not in CONTAINERS:
            continue
        items.append({"name": parts[0], "cpu": percent(parts[1]),
                      "memory": parts[2].strip(), "memory_percent": percent(parts[3]),
                      "network": parts[4].strip(), "block": parts[5].strip()})
    return sorted(items, key=lambda x: x["name"])


def save_container_history():
    now = datetime.now().astimezone()
    record = {"timestamp": now.isoformat(timespec="seconds"),
              "date": now.date().isoformat(), "items": collect_container_stats()}
    with container_history_lock:
        records = []
        try:
            with open(CONTAINER_HISTORY_FILE, encoding="utf-8") as f:
                data = json.load(f)
                if isinstance(data, list):
                    records = data
        except (OSError, ValueError):
            pass
        records = [x for x in records if isinstance(x, dict)
                   and x.get("date", "") >= (now.date() - timedelta(days=180)).isoformat()]
        records = [x for x in records if x.get("timestamp") != record["timestamp"]]
        records.append(record)
        records.sort(key=lambda x: x.get("timestamp", ""))
        tmp = CONTAINER_HISTORY_FILE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(records, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, CONTAINER_HISTORY_FILE)


def hourly_container_history_loop():
    while True:
        now = datetime.now().astimezone()
        next_hour = now.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        time.sleep(max(1, (next_hour - now).total_seconds()))
        try:
            save_container_history()
        except Exception as e:
            print("Не удалось сохранить часовую статистику контейнеров: %s" % e, file=sys.stderr)


def server_lan_ip():
    """Определяет IPv4-адрес сервера для ссылок на веб-публикации."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        # connect() выбирает интерфейс маршрута, не отправляя пакет адресату.
        sock.connect(("192.0.2.1", 80))
        ip = sock.getsockname()[0]
        if ip and not ip.startswith("127."):
            return ip
    except OSError:
        pass
    finally:
        sock.close()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127."):
                return ip
    except OSError:
        pass
    return "127.0.0.1"


def parse_rac(text):
    items, cur = [], {}
    for line in text.splitlines():
        if not line.strip():
            if cur:
                items.append(cur); cur = {}
            continue
        if ":" in line:
            k, v = line.split(":", 1)
            cur[k.strip()] = v.strip().strip('"')
    if cur:
        items.append(cur)
    return items



def rac_infobase_details(infobase_id, infobase_name=""):
    """Получает параметры ИБ, используя сохранённые учётные данные при необходимости."""
    if not UUID_RE.fullmatch(str(infobase_id or "")):
        return {}

    # Сначала пробуем запрос без авторизации в самой ИБ. Если RAC требует
    # администратора ИБ, используем уже сохранённые для этой базы реквизиты
    # расписаний резервного копирования или обновления.
    credentials = []
    if infobase_name:
        default_credential = get_base_credentials(infobase_name)
        default_pair = (str(default_credential.get("username") or "").strip(),
                        str(default_credential.get("password") or ""))
        if default_pair[0] or default_pair[1]:
            credentials.append(default_pair)
        with backup_schedule_lock:
            backup_credential = dict((backup_schedule.get("credentials") or {}).get(infobase_name, {}))
        with update_schedule_lock:
            update_credential = dict((update_schedule.get("credentials") or {}).get(infobase_name, {}))
            if not update_credential:
                update_credential = {
                    "username": update_schedule.get("username", ""),
                    "password": update_schedule.get("password", "")
                }
        for item in (backup_credential, update_credential):
            username = str(item.get("username") or "").strip()
            password = str(item.get("password") or "")
            if username or password:
                pair = (username, password)
                if pair not in credentials:
                    credentials.append(pair)

    last_error = ""
    for username, password in [("", "")] + credentials:
        command = RAC_PRE + (
            'if [ -n "$2" ] || [ -n "$3" ]; then '
            '$R infobase info --cluster=$C --infobase="$1" '
            '--infobase-user="$2" --infobase-pwd="$3"; '
            'else $R infobase info --cluster=$C --infobase="$1"; fi'
        )
        result = dk("exec", "onec-server", "bash", "-c", command, "_",
                    str(infobase_id), username, password)
        output = (result.stdout or "") + ("\n" + result.stderr if result.stderr else "")
        parsed = parse_rac(output)
        if result.returncode == 0 and parsed:
            details = parsed[0]
            db_name = details.get("db-name") or details.get("db_name") or details.get("db-name ")
            if db_name:
                details["db-name"] = db_name
                return details
        last_error = (result.stderr or result.stdout or "RAC не вернул параметры базы SQL").strip()
    return {"db-name-error": last_error[:500]} if last_error else {"db-name-error": "Не удалось получить параметры SQL"}


def read_env(d):
    env, p = {}, os.path.join(d, ".env")
    if os.path.isfile(p):
        for line in open(p, encoding="utf-8", errors="replace"):
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1); v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
                v = v[1:-1]
            env[k.strip()] = v
    return env


def write_env_value(path, key, value):
    """Записывает KEY=value в .env, сохраняя остальные строки и комментарии."""
    lines = []
    if os.path.isfile(path):
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = f.read().splitlines()
    found = False
    for i, line in enumerate(lines):
        if line.strip().startswith(key + "="):
            lines[i] = "%s=%s" % (key, value)
            found = True
            break
    if not found:
        if lines and lines[-1].strip():
            lines.append("")
        lines.append("%s=%s" % (key, value))
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines) + "\n")



# Настройки .env, доступные из веб-панели. Неизвестные ключи не принимаются.
ENV_SETTINGS = {
    "server": {
        "ONEC_VERSION": "Версия платформы 1С", "POSTGRES_USER": "Пользователь PostgreSQL",
        "POSTGRES_PASSWORD": "Пароль PostgreSQL",
        "SERVER_BASE_IMAGE": "Базовый образ сервера", "POSTGRES_BASE_IMAGE": "Базовый образ PostgreSQL",
        "BACKUP_DIR": "Каталог резервных копий", "SERVER_MEMORY_LIMIT": "Лимит памяти сервера",
        "POSTGRES_MEMORY_LIMIT": "Лимит памяти PostgreSQL"
    },
}
ENV_SECRET_KEYS = {"POSTGRES_PASSWORD"}


def settings_snapshot():
    result = {}
    for section, keys in ENV_SETTINGS.items():
        directory = cfg["server_dir"]
        values = read_env(directory)
        result[section] = {key: {"label": label, "value": "" if key in ENV_SECRET_KEYS else values.get(key, ""),
                                "configured": bool(values.get(key, "")) if key in ENV_SECRET_KEYS else None,
                                "secret": key in ENV_SECRET_KEYS}
                           for key, label in keys.items()}
    return result


def save_settings(body):
    changed = []
    old_backup_dir = os.path.realpath(data_dir("backups"))
    for section, keys in ENV_SETTINGS.items():
        values = body.get(section, {})
        if not isinstance(values, dict):
            raise ValueError("неверный формат настроек: " + section)
        directory = cfg["server_dir"]
        if not os.path.isdir(directory):
            raise ValueError("каталог проекта не найден: " + directory)
        path = os.path.join(directory, ".env")
        for key, raw in values.items():
            if key not in keys:
                raise ValueError("недопустимый параметр .env: " + str(key))
            value = str(raw)
            if key in ENV_SECRET_KEYS and value == "":
                continue
            if key == "BACKUP_DIR":
                value = os.path.expanduser(value.strip())
                if not value:
                    raise ValueError("укажите каталог резервных копий")
                if not os.path.isabs(value):
                    value = os.path.abspath(os.path.join(directory, value))
                if not os.path.isdir(value):
                    raise ValueError("каталог резервных копий не существует или недоступен: " + value)
            if len(value) > 500 or any(ord(ch) < 32 for ch in value):
                raise ValueError("недопустимое значение параметра " + key)
            if any(ch in value for ch in ('"', "'", "\\", "#", "$")):
                raise ValueError("параметр %s содержит символы, несовместимые с форматом .env: кавычки, #, $ и обратная косая черта не поддерживаются" % key)
            if key in ("SERVER_MEMORY_LIMIT", "POSTGRES_MEMORY_LIMIT") and not MEM_RE.match(value.lower()):
                raise ValueError("%s: укажите 0 или значение, например 8g или 512m" % key)
            if key == "ONEC_VERSION" and value and not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+", value):
                raise ValueError("ONEC_VERSION должен иметь формат 8.5.1.1522")
            write_env_value(path, key, value)
            changed.append(section + ":" + key)
    new_backup_dir = os.path.realpath(data_dir("backups"))
    return {"saved": changed, "backup_dir": new_backup_dir,
            "backup_dir_changed": old_backup_dir != new_backup_dir}


def data_dir(kind):
    if kind == "backups":
        # Должен совпадать с BACKUP_DIR в docker-compose.yml и common.sh:
        # этот каталог используется и веб-загрузкой, и контейнером onec-server.
        base, key, default = cfg["server_dir"], "BACKUP_DIR", "./backups"
    else:
        base, key, default = cfg["server_dir"], None, "./licenses"
    val = read_env(base).get(key, default) if key else default
    return os.path.normpath(os.path.join(base, os.path.expanduser(val)))


def backup_base_dir(base_name, kind=None):
    """Каталог конкретной информационной базы и его подкаталоги."""
    name = str(base_name or "").strip()
    if not NAME_RE.fullmatch(name):
        raise ValueError("недопустимое имя информационной базы")
    root = os.path.join(data_dir("backups"), name)
    # Каждая ИБ всегда получает полный набор каталогов, даже если пока
    # выполняется только одна операция (например, загрузка .cf).
    os.makedirs(root, exist_ok=True)
    for folder in ("dt", "cf", "pg", "logs"):
        os.makedirs(os.path.join(root, folder), exist_ok=True)
    if kind:
        if kind not in ("dt", "cf", "pg", "logs"):
            raise ValueError("недопустимый тип каталога резервной копии")
        root = os.path.join(root, kind)
    return root


def walk_files(d, rel=""):
    """Обход каталога со вложенными папками (для веб-обзора резервных копий)."""
    out = []
    try:
        entries = sorted(os.scandir(d), key=lambda e: (not e.is_dir(follow_symlinks=False), e.name.lower()))
    except OSError:
        return out
    dirs, files = [], []
    for e in entries:
        if e.name.startswith(".") or e.is_symlink():
            continue
        r = (rel + "/" + e.name) if rel else e.name
        if e.is_dir(follow_symlinks=False):
            dirs.append({"name": e.name, "path": r, "type": "dir"})
            dirs.extend(walk_files(e.path, r))
        elif e.is_file():
            try:
                files.append({"name": e.name, "path": r, "type": "file",
                              "size": e.stat().st_size, "mtime": e.stat().st_mtime})
            except OSError:
                pass
    return dirs + files


def list_files(kind):
    d, out = data_dir(kind), []
    if os.path.isdir(d):
        for n in os.listdir(d):
            p = os.path.join(d, n)
            if os.path.isfile(p) and not n.startswith("."):
                out.append({"name": n, "size": os.path.getsize(p), "mtime": os.path.getmtime(p)})
    out.sort(key=lambda x: x["mtime"], reverse=True)
    return {"dir": d, "files": out, "tree": walk_files(d)}


def manage_backup_files(body):
    """Удаляет файл или очищает выбранную папку только внутри BACKUP_DIR."""
    operation = str(body.get("operation") or "")
    relative = str(body.get("path") or "")
    if operation not in ("delete_file", "clean_folder"):
        raise ValueError("неизвестная операция с файлами")
    if not relative or len(relative) > 1000 or relative.startswith(("/", "\\\\")) or "\x00" in relative:
        raise ValueError("недопустимый путь")
    parts = relative.split("/")
    if any(not part or part in (".", "..") or part.startswith(".") or
           any(ord(ch) < 32 or ch in "\\\\:" for ch in part) for part in parts):
        raise ValueError("недопустимый путь")
    root = os.path.realpath(data_dir("backups"))
    target = os.path.join(root, *parts)
    # Не допускаем символьные ссылки ни в одном компоненте пути.
    current = root
    for part in parts:
        current = os.path.join(current, part)
        if os.path.islink(current):
            raise ValueError("операции с символическими ссылками запрещены")
    resolved = os.path.realpath(target)
    if not resolved.startswith(root + os.sep):
        raise ValueError("нельзя выходить за пределы каталога резервных копий")
    if operation == "delete_file":
        if not os.path.isfile(target):
            raise ValueError("файл не найден")
        os.remove(target)
        return {"ok": True, "operation": operation, "path": relative}
    if not os.path.isdir(target):
        raise ValueError("папка не найдена")
    removed = {"files": 0, "folders": 0}
    def clear_visible(directory):
        for entry in os.scandir(directory):
            # Скрытые временные файлы загрузки и ссылки не затрагиваем.
            if entry.name.startswith(".") or entry.is_symlink():
                continue
            if entry.is_dir(follow_symlinks=False):
                clear_visible(entry.path)
                try:
                    os.rmdir(entry.path)
                    removed["folders"] += 1
                except OSError:
                    # Оставляем каталоги со скрытыми/защищёнными элементами.
                    pass
            elif entry.is_file(follow_symlinks=False):
                os.remove(entry.path)
                removed["files"] += 1
    clear_visible(target)
    return {"ok": True, "operation": operation, "path": relative,
            "removed_files": removed["files"], "removed_folders": removed["folders"]}


# ---------------- фоновые задачи ----------------
class Job:
    MAX_LINES = 3000
    MAX_LINE_LENGTH = 8000

    def __init__(self, title):
        self.id, self.title = secrets.token_hex(6), title
        self.lines, self.line_offset = [], 0
        self.status, self.rc, self.started = "running", None, time.time()
        self.lock = threading.Lock()

    def append(self, line):
        line = str(line).rstrip("\n")
        if len(line) > self.MAX_LINE_LENGTH:
            line = line[:self.MAX_LINE_LENGTH] + " … [строка сокращена]"
        with self.lock:
            self.lines.append(line)
            if len(self.lines) > self.MAX_LINES:
                remove = len(self.lines) - self.MAX_LINES
                del self.lines[:remove]
                self.line_offset += remove

    def snapshot(self, since=0):
        with self.lock:
            start = max(0, int(since) - self.line_offset)
            return {"title": self.title, "status": self.status, "rc": self.rc,
                    "lines": self.lines[start:], "next": self.line_offset + len(self.lines),
                    "line_offset": self.line_offset}


MAX_ACTIVE_JOBS = 4


def run_job(title, argv, cwd=None):
    job = Job(title)
    with jobs_lock:
        active = sum(1 for item in jobs.values() if item.status == "running")
        if active >= MAX_ACTIVE_JOBS:
            raise ValueError("Слишком много одновременных операций (максимум %d). Дождитесь завершения текущих задач." % MAX_ACTIVE_JOBS)
        jobs[job.id] = job
        # Не удаляем выполняющиеся задачи: их идентификаторы нужны веб-панели.
        finished = sorted((item for item in jobs.values() if item.status != "running"),
                          key=lambda item: item.started)
        while len(jobs) > 50 and finished:
            expired = finished.pop(0)
            jobs.pop(expired.id, None)
    env = os.environ.copy()
    env["DOCKER"] = " ".join(cfg["docker"] or ["docker"])

    def worker():
        try:
            p = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                 stderr=subprocess.STDOUT, text=True, errors="replace", bufsize=1)
            for line in p.stdout:
                job.append(line)
            job.rc = p.wait()
        except Exception as e:
            job.append("Не удалось запустить: %s" % e)
            job.rc = -1
        finally:
            with job.lock:
                job.status = "done" if job.rc == 0 else "error"

    threading.Thread(target=worker, daemon=True).start()
    return job.id


def project(name):
    d = cfg["server_dir"]
    if not os.path.isdir(d):
        raise ValueError("папка проекта не найдена: %s" % d)
    return d


def script_job(title, proj, script, *args):
    d = project(proj)
    path = os.path.join(d, script)
    if not os.path.isfile(path):
        raise ValueError("нет скрипта %s" % path)
    return run_job(title, ["bash", path] + [str(a) for a in args], cwd=d)


def rac_job(title, key, *args):
    if not cfg["docker"]:
        raise ValueError("Docker недоступен")
    return run_job(title, cfg["docker"] + ["exec", "onec-server", "bash", "-c", RAC[key], "_"] + list(args))


# ---------------- действия ----------------
def need(body, key, rx=None, maxlen=200):
    v = str(body.get(key, "")).strip()
    if not v or len(v) > maxlen or any(ord(c) < 32 for c in v):
        raise ValueError("не задано или некорректно поле: %s" % key)
    if rx and not rx.match(v):
        raise ValueError("недопустимые символы в поле: %s" % key)
    return v



def migrate_legacy_backups():
    """Переносит старые файлы ИБ_дата.dt/.cf в backups/ИБ/тип."""
    root = data_dir("backups")
    for kind in ("dt", "cf"):
        legacy = os.path.join(root, kind)
        if not os.path.isdir(legacy):
            continue
        try:
            entries = list(os.scandir(legacy))
        except OSError:
            continue
        for entry in entries:
            if not entry.is_file(follow_symlinks=False):
                continue
            match = re.fullmatch(r"([A-Za-z0-9_.-]{1,64})_\d{8}_\d{6}\." + kind, entry.name, re.I)
            if not match:
                continue
            target = os.path.join(backup_base_dir(match.group(1), kind), entry.name)
            if not os.path.exists(target):
                try:
                    shutil.move(entry.path, target)
                except OSError as exc:
                    print("Не удалось перенести старую копию %s: %s" % (entry.path, exc), file=sys.stderr)
        old_monthly = os.path.join(legacy, "monthly")
        if os.path.isdir(old_monthly):
            for entry in os.scandir(old_monthly):
                match = re.fullmatch(r"([A-Za-z0-9_.-]{1,64})_\d{8}_\d{6}\." + kind, entry.name, re.I)
                if not entry.is_file(follow_symlinks=False) or not match:
                    continue
                target_dir = os.path.join(backup_base_dir(match.group(1), kind), "monthly")
                os.makedirs(target_dir, exist_ok=True)
                target = os.path.join(target_dir, entry.name)
                if not os.path.exists(target):
                    try:
                        shutil.move(entry.path, target)
                    except OSError as exc:
                        print("Не удалось перенести месячную копию %s: %s" % (entry.path, exc), file=sys.stderr)
    # Старые дампы PostgreSQL лежали в корне backups или backups/pg.
    for legacy_pg in (root, os.path.join(root, "pg")):
        if not os.path.isdir(legacy_pg):
            continue
        for entry in os.scandir(legacy_pg):
            if not entry.is_file(follow_symlinks=False):
                continue
            match = re.fullmatch(r"([A-Za-z0-9_.-]{1,63})_\d{8}_\d{6}\.dump", entry.name, re.I)
            if not match:
                continue
            target_dir = backup_base_dir(match.group(1), "pg")
            target = os.path.join(target_dir, entry.name)
            if not os.path.exists(target):
                try:
                    shutil.move(entry.path, target)
                except OSError as exc:
                    print("Не удалось перенести старый дамп %s: %s" % (entry.path, exc), file=sys.stderr)


# ---------------- автоматические резервные копии ----------------
backup_schedule_lock = threading.Lock()
backup_schedule = {"enabled": False, "daily_time": "02:00", "monthly_enabled": False, "max_backups": 10, "last_run": None, "next_run": None, "monthly_next_run": None, "last_result": "Расписание не настроено"}
backup_schedule_path = None
backup_running = False


def save_backup_schedule():
    if not backup_schedule_path:
        return
    tmp = backup_schedule_path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(backup_schedule, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600)
    os.replace(tmp, backup_schedule_path)


def next_daily_backup(clock_time, now=None):
    """Следующий ежедневный запуск по локальному времени сервера."""
    now = now or datetime.now()
    hour, minute = map(int, clock_time.split(":"))
    candidate = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=1)
    return candidate.timestamp()


def next_monthly_backup(now=None):
    """Первое число следующего месяца в 02:00 по локальному времени сервера."""
    now = now or datetime.now()
    if now.month == 12:
        first = datetime(now.year + 1, 1, 1, 2, 0, 0)
    else:
        first = datetime(now.year, now.month + 1, 1, 2, 0, 0)
    return first.timestamp()


def load_backup_schedule():
    global backup_schedule_path
    backup_schedule_path = os.path.join(cfg["server_dir"], ".backup-schedule.json")
    try:
        with open(backup_schedule_path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            clock_time = data.get("daily_time", "02:00")
            maximum = int(data.get("max_backups", 10))
            if not isinstance(clock_time, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock_time):
                clock_time = "02:00"
            if 1 <= maximum <= 1000:
                backup_schedule.update(data)
                backup_schedule["daily_time"] = clock_time
                backup_schedule["max_backups"] = maximum
                backup_schedule["monthly_enabled"] = data.get("monthly_enabled") is True
                backup_schedule["next_run"] = (backup_schedule.get("next_run") or
                    (next_daily_backup(clock_time) if backup_schedule.get("enabled") else None))
    except FileNotFoundError:
        pass
    except Exception as e:
        print("Не удалось прочитать расписание бэкапов: %s" % e, file=sys.stderr)


def backup_schedule_snapshot():
    with backup_schedule_lock:
        result = dict(backup_schedule)
        credentials = result.pop("credentials", {}) or {}
        result["credential_status"] = {
            name: {"username": item.get("username", ""), "has_password": bool(item.get("password"))}
            for name, item in credentials.items() if isinstance(item, dict)
        }
        result["running"] = backup_running
        with backup_runs_lock:
            result["runs"] = [{"id": x["id"], "base": x["base"], "kind": x["kind"],
                "status": x["status"], "result": x.get("result", "")}
                for x in backup_runs.values()
                if x.get("status") not in ("Завершено", "Остановлено", "Ошибка")]
        return result


def stop_automation_request(body):
    """Отключает выбранное расписание, не прерывая уже выполняющуюся операцию."""
    kind = body.get("type")
    if kind in ("daily_backup_base", "monthly_backup_base"):
        base = body.get("base")
        if not isinstance(base, str) or not NAME_RE.fullmatch(base):
            raise ValueError("Не указана корректная база 1С")
        monthly = kind == "monthly_backup_base"
        disabled_key = "disabled_monthly_bases" if monthly else "disabled_daily_bases"
        with backup_schedule_lock:
            disabled = set(backup_schedule.get(disabled_key) or [])
            disabled.add(base)
            backup_schedule[disabled_key] = sorted(disabled)
            save_backup_schedule()
        stopped = False
        run_kind = "monthly" if monthly else "daily"
        with backup_runs_lock:
            for item in backup_runs.values():
                if item.get("base") == base and item.get("kind") == run_kind and item.get("status") not in ("Завершено", "Остановлено", "Ошибка"):
                    item["cancel"].set()
                    proc = item.get("process")
                    if proc and proc.poll() is None:
                        try: os.killpg(proc.pid, signal.SIGTERM)
                        except Exception:
                            try: proc.terminate()
                            except Exception: pass
                    stopped = True
        return {"ok": True, "running": stopped, "base": base}
    if kind == "daily_backup":
        with backup_schedule_lock:
            backup_schedule["enabled"] = False
            backup_schedule["next_run"] = None
            if not backup_schedule.get("monthly_enabled"):
                backup_schedule["last_result"] = "Ежедневное резервное копирование выключено"
            save_backup_schedule()
            return {"ok": True, "running": backup_running}
    if kind == "monthly_backup":
        with backup_schedule_lock:
            backup_schedule["monthly_enabled"] = False
            backup_schedule["monthly_next_run"] = None
            if not backup_schedule.get("enabled"):
                backup_schedule["last_result"] = "Ежемесячное резервное копирование выключено"
            save_backup_schedule()
            return {"ok": True, "running": backup_running}
    if kind == "update_base":
        base = body.get("base")
        if not isinstance(base, str) or not NAME_RE.fullmatch(base):
            raise ValueError("Не указана корректная база 1С")
        with update_schedule_lock:
            update_schedule["bases"] = [x for x in update_schedule.get("bases", []) if x != base]
            update_schedule["base"] = update_schedule["bases"][0] if update_schedule["bases"] else ""
            if not update_schedule["bases"]:
                update_schedule["enabled"] = False
                update_schedule["next_run"] = None
            update_schedule["last_result"] = "Автоматизация обновления базы %s выключена" % base
            save_update_schedule()
        stopped = False
        with update_runs_lock:
            for item in update_runs.values():
                if item.get("base") == base and item.get("status") not in ("Завершено", "Остановлено", "Ошибка"):
                    item["cancel"].set()
                    proc = item.get("process")
                    if proc and proc.poll() is None:
                        try: os.killpg(proc.pid, signal.SIGTERM)
                        except Exception:
                            try: proc.terminate()
                            except Exception: pass
                    stopped = True
        return {"ok": True, "running": stopped, "base": base}
    if kind == "update":
        with update_schedule_lock:
            update_schedule["enabled"] = False
            update_schedule["next_run"] = None
            update_schedule["last_result"] = "Автоматическое обновление выключено"
            save_update_schedule()
        with update_runs_lock:
            for item in update_runs.values():
                if item.get("status") not in ("Завершено", "Остановлено", "Ошибка"):
                    item["cancel"].set()
                    proc = item.get("process")
                    if proc and proc.poll() is None:
                        try: os.killpg(proc.pid, signal.SIGTERM)
                        except Exception:
                            try: proc.terminate()
                            except Exception: pass
        return {"ok": True, "running": update_running}
    raise ValueError("Неизвестный тип автоматизации")


def save_backup_schedule_request(body):
    enabled = body.get("enabled") is True
    monthly_enabled = body.get("monthly_enabled") is True
    clock_time = body.get("daily_time", "02:00")
    if not isinstance(clock_time, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock_time):
        raise ValueError("Укажите корректное ежедневное время в формате ЧЧ:ММ")
    try:
        maximum = int(body.get("max_backups", 10))
    except (TypeError, ValueError):
        raise ValueError("Максимальное количество копий должно быть числом")
    if maximum < 1 or maximum > 1000:
        raise ValueError("Максимальное количество обычных бэкапов должно быть от 1 до 1000")
    selected = body.get("selected_bases", [])
    if not isinstance(selected, list) or any(not isinstance(x, str) or not NAME_RE.fullmatch(x) for x in selected):
        raise ValueError("Некорректный список информационных баз")
    if len(selected) != len(set(selected)):
        raise ValueError("В списке баз есть повторения")
    if (enabled or monthly_enabled) and not selected:
        raise ValueError("Выберите хотя бы одну базу для автоматического резервного копирования")
    raw_credentials = body.get("credentials", {})
    if not isinstance(raw_credentials, dict):
        raise ValueError("Некорректные учётные данные баз")
    with backup_schedule_lock:
        credentials = dict(backup_schedule.get("credentials") or {})
        for base_name in selected:
            item = raw_credentials.get(base_name, {})
            if not isinstance(item, dict):
                raise ValueError("Некорректные учётные данные базы " + base_name)
            username = item.get("username", "")
            password = item.get("password", "")
            if not isinstance(username, str) or len(username) > 256 or not isinstance(password, str) or len(password) > 1024:
                raise ValueError("Логин или пароль слишком длинный")
            username = username.strip()
            if password:
                credentials[base_name] = {"username": username, "password": password}
            elif username:
                previous = credentials.get(base_name, {})
                credentials[base_name] = {"username": username, "password": previous.get("password", "")}
            elif base_name in credentials and not item.get("keep_existing", False):
                credentials.pop(base_name, None)
        backup_schedule["credentials"] = credentials
        backup_schedule["selected_bases"] = selected
        # Повторное сохранение расписания включает выбранные базы обратно.
        backup_schedule["disabled_daily_bases"] = []
        backup_schedule["disabled_monthly_bases"] = []
        backup_schedule["enabled"] = enabled
        backup_schedule["daily_time"] = clock_time
        backup_schedule["monthly_enabled"] = monthly_enabled
        backup_schedule["max_backups"] = maximum
        backup_schedule["next_run"] = next_daily_backup(clock_time) if enabled else None
        backup_schedule["monthly_next_run"] = next_monthly_backup() if monthly_enabled else None
        backup_schedule["last_result"] = ("Расписание сохранено. " +
            ("Ежедневные копии — каждый день в %s. " % clock_time if enabled else "") +
            ("Ежемесячная копия — 1-го числа в 02:00. " if monthly_enabled else ""))
        if not enabled and not monthly_enabled:
            backup_schedule["last_result"] = "Автоматическое резервное копирование выключено"
        save_backup_schedule()
        result = dict(backup_schedule)
        result["running"] = backup_running
        return result

def prune_regular_backups(base_name, maximum):
    """Ограничивает число обычных .dt для базы; monthly/ не затрагивает."""
    directory = os.path.join(backup_base_dir(base_name), "dt")
    if not os.path.isdir(directory):
        return
    pattern = re.compile(r"^" + re.escape(base_name) + r"_\d{8}_\d{6}\.dt$")
    files = []
    for entry in os.scandir(directory):
        if entry.is_file(follow_symlinks=False) and pattern.fullmatch(entry.name):
            files.append((entry.stat().st_mtime, entry.path))
    files.sort(reverse=True)
    for _, path in files[maximum:]:
        try:
            os.remove(path)
            print("Удалена старая обычная копия: " + path, flush=True)
        except OSError as e:
            print("Не удалось удалить старую копию %s: %s" % (path, e), flush=True)


def move_to_monthly(base_name):
    """Переносит созданный месячный .dt в отдельный каталог, не участвующий в ротации."""
    directory = os.path.join(backup_base_dir(base_name), "dt")
    pattern = re.compile(r"^" + re.escape(base_name) + r"_\d{8}_\d{6}\.dt$")
    candidates = []
    if os.path.isdir(directory):
        for entry in os.scandir(directory):
            if entry.is_file(follow_symlinks=False) and pattern.fullmatch(entry.name):
                candidates.append((entry.stat().st_mtime, entry.path))
    if not candidates:
        raise RuntimeError("созданный файл месячной копии базы %s не найден" % base_name)
    _, source = max(candidates)
    target_dir = os.path.join(directory, "monthly")
    os.makedirs(target_dir, exist_ok=True)
    target = os.path.join(target_dir, os.path.basename(source))
    shutil.move(source, target)
    return target


def rac_call(*args, timeout=60):
    """Выполняет одну команду RAC внутри контейнера сервера 1С."""
    command = cfg["docker"] + ["exec", "onec-server", "/opt/1cv8/current/rac"] + list(args)
    result = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=timeout)
    if result.returncode:
        raise RuntimeError((result.stderr or result.stdout).strip() or
                           "ошибка RAC: " + " ".join(args[:2]))
    return result.stdout


def lock_infobase_for_backup(base_name, credential, keep_sessions_denied=False):
    """Запрещает новые сеансы и регламентные задания, завершает текущие сеансы."""
    username = (credential or {}).get("username", "").strip()
    password = (credential or {}).get("password", "")
    if not username or not password:
        raise RuntimeError("для автоматического отключения пользователей базы %s "
                           "укажите логин и пароль администратора 1С в настройках автобэкапа" % base_name)

    clusters = parse_rac(rac_call("cluster", "list"))
    cluster = next((x.get("cluster") for x in clusters if x.get("cluster")), None)
    if not cluster:
        raise RuntimeError("кластер 1С не найден")

    bases = parse_rac(rac_call("infobase", "summary", "list", "--cluster=" + cluster))
    info = next((x for x in bases if (x.get("name") or x.get("Name")) == base_name), None)
    infobase_id = (info or {}).get("infobase")
    if not infobase_id:
        raise RuntimeError("не найден идентификатор информационной базы " + base_name)

    permission_code = secrets.token_hex(8)
    common = ["--cluster=" + cluster, "--infobase=" + infobase_id]
    auth = ["--infobase-user=" + username, "--infobase-pwd=" + password]
    locked = False
    try:
        rac_call("infobase", "update", *common, *auth,
                 "--sessions-deny=on", "--scheduled-jobs-deny=on",
                 "--denied-message=Выполняется автоматическое резервное копирование",
                 "--permission-code=" + permission_code)
        locked = True
        print("[%s] Запрещены новые подключения и регламентные задания" % base_name, flush=True)

        for attempt in range(30):
            sessions = parse_rac(rac_call("session", "list", *common))
            ids = [item.get("session") for item in sessions if item.get("session")]
            if not ids:
                print("[%s] Все пользовательские сеансы завершены" % base_name, flush=True)
                if keep_sessions_denied:
                    print("[%s] Новые подключения и регламентные задания остаются запрещены на время операции" % base_name, flush=True)
                    return {"cluster": cluster, "infobase": infobase_id, "auth": auth,
                            "locked": True, "sessions_reenabled": False}
                # Для выгрузки .dt разрешаем новые сеансы, но оставляем регламентные задания запрещёнными.
                rac_call("infobase", "update", *common, *auth,
                         "--sessions-deny=off", "--scheduled-jobs-deny=on",
                         "--permission-code=" + permission_code)
                print("[%s] Новые подключения разрешены; начинается выгрузка .dt" % base_name, flush=True)
                return {"cluster": cluster, "infobase": infobase_id, "auth": auth,
                        "locked": True, "sessions_reenabled": True}
            for session_id in ids:
                rac_call("session", "terminate", "--cluster=" + cluster, "--session=" + session_id)
            print("[%s] Завершено сеансов: %d; ожидание отключения..." %
                  (base_name, len(ids)), flush=True)
            time.sleep(2)
        raise RuntimeError("не удалось завершить все сеансы базы %s за 60 секунд" % base_name)
    except Exception:
        if locked:
            try:
                rac_call("infobase", "update", *common, *auth,
                         "--sessions-deny=off", "--scheduled-jobs-deny=off")
                print("[%s] Блокировка снята после ошибки подготовки" % base_name, flush=True)
            except Exception as unlock_error:
                print("[%s] КРИТИЧЕСКИ: не удалось снять блокировку: %s" %
                      (base_name, unlock_error), flush=True)
        raise


def unlock_infobase_after_backup(base_name, lock_info):
    if not lock_info or not lock_info.get("locked"):
        return
    rac_call("infobase", "update",
             "--cluster=" + lock_info["cluster"],
             "--infobase=" + lock_info["infobase"],
             *lock_info["auth"], "--sessions-deny=off", "--scheduled-jobs-deny=off")
    print("[%s] Подключения и регламентные задания снова разрешены" % base_name, flush=True)



# ---------------- еженедельное автоматическое обновление .cf ----------------
update_schedule_lock = threading.Lock()
update_schedule = {"enabled": False, "base": "", "bases": [], "terminate_users": False, "yandex_url": "", "weekday": 6,
                   "weekly_time": "03:00", "username": "", "password": "", "db_password": "",
                   "next_run": None, "last_run": None, "last_result": "Расписание не настроено"}
update_schedule_path = None
update_running = False

def next_weekly_update(weekday, clock_time, now=None):
    now = now or datetime.now()
    hour, minute = map(int, clock_time.split(":"))
    days = (int(weekday) - now.weekday()) % 7
    candidate = (now + timedelta(days=days)).replace(hour=hour, minute=minute, second=0, microsecond=0)
    if candidate <= now:
        candidate += timedelta(days=7)
    return candidate.timestamp()

def save_update_schedule():
    if not update_schedule_path: return
    tmp = update_schedule_path + ".tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(update_schedule, f, ensure_ascii=False, indent=2)
    os.chmod(tmp, 0o600); os.replace(tmp, update_schedule_path)

def load_update_schedule():
    global update_schedule_path
    update_schedule_path = os.path.join(cfg["server_dir"], ".update-schedule.json")
    try:
        with open(update_schedule_path, encoding="utf-8") as f:
            data = json.load(f)
        if isinstance(data, dict):
            update_schedule.update(data)
            update_schedule["terminate_users"] = update_schedule.get("terminate_users") is True
            saved_bases = update_schedule.get("bases")
            if not isinstance(saved_bases, list) or not saved_bases:
                legacy_base = str(update_schedule.get("base", "")).strip()
                saved_bases = [legacy_base] if legacy_base and NAME_RE.fullmatch(legacy_base) else []
            update_schedule["bases"] = list(dict.fromkeys(
                str(name).strip() for name in saved_bases
                if isinstance(name, str) and NAME_RE.fullmatch(name.strip())
            ))
            update_schedule["base"] = update_schedule["bases"][0] if update_schedule["bases"] else ""
            saved_credentials = update_schedule.get("credentials")
            if not isinstance(saved_credentials, dict):
                saved_credentials = {}
            legacy = {
                "username": str(update_schedule.get("username", "")),
                "password": str(update_schedule.get("password", "")),
                "db_password": str(update_schedule.get("db_password", ""))
            }
            for name in update_schedule["bases"]:
                saved_credentials.setdefault(name, dict(legacy))
            update_schedule["credentials"] = saved_credentials
            if not isinstance(update_schedule.get("weekday"), int) or not 0 <= update_schedule["weekday"] <= 6:
                update_schedule["weekday"] = 6
            if not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", str(update_schedule.get("weekly_time", ""))):
                update_schedule["weekly_time"] = "03:00"
            if update_schedule.get("enabled") and not update_schedule.get("next_run"):
                update_schedule["next_run"] = next_weekly_update(update_schedule["weekday"], update_schedule["weekly_time"])
    except FileNotFoundError: pass
    except Exception as e: print("Не удалось прочитать расписание обновлений: %s" % e, file=sys.stderr)

def update_schedule_snapshot():
    with update_schedule_lock:
        result = dict(update_schedule)
        credentials = result.pop("credentials", {})
        result.pop("password", None)
        result.pop("db_password", None)
        result.pop("username", None)
        result["credential_status"] = {
            name: {
                "username": str((item or {}).get("username", "")),
                "password_set": bool((item or {}).get("password")),
                "db_password_set": bool((item or {}).get("db_password"))
            }
            for name, item in credentials.items() if isinstance(item, dict)
        }
        result["running"] = update_running
        with update_runs_lock:
            result["runs"] = [{"id": x["id"], "base": x["base"], "status": x["status"],
                "result": x.get("result", ""), "started_at": x.get("started_at")}
                for x in update_runs.values()
                if x.get("status") not in ("Завершено", "Остановлено", "Ошибка")]
        return result

def save_update_schedule_request(body):
    enabled = body.get("enabled") is True
    raw_bases = body.get("bases")
    if raw_bases is None:
        raw_bases = [body.get("base", "")]
    if not isinstance(raw_bases, list):
        raise ValueError("Выберите одну или несколько информационных баз 1С")
    selected_bases = list(dict.fromkeys(
        str(name).strip() for name in raw_bases
        if isinstance(name, str) and NAME_RE.fullmatch(name.strip())
    ))
    base = selected_bases[0] if selected_bases else ""
    url = str(body.get("yandex_url", "")).strip()
    raw_credentials = body.get("credentials", {})
    if not isinstance(raw_credentials, dict):
        raise ValueError("Некорректные учётные данные информационных баз")
    terminate_users = body.get("terminate_users") is True
    weekday = body.get("weekday", 6)
    clock_time = body.get("weekly_time", "03:00")
    if enabled and not selected_bases:
        raise ValueError("Выберите хотя бы одну информационную базу 1С")
    if enabled:
        parsed = urlparse(url)
        if parsed.scheme != "https" or (parsed.hostname or "").lower() not in {"disk.yandex.ru","yadi.sk","disk.yandex.com","disk.yandex.kz","disk.yandex.com.tr"} or not parsed.path.startswith(("/d/","/i/")) or parsed.username or parsed.password:
            raise ValueError("Укажите публичную HTTPS-ссылку на файл .cf в Яндекс Диске")
    try:
        weekday = int(weekday)
    except (TypeError, ValueError):
        raise ValueError("Некорректный день недели")
    if weekday < 0 or weekday > 6:
        raise ValueError("Некорректный день недели")
    if not isinstance(clock_time, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", clock_time):
        raise ValueError("Укажите время в формате ЧЧ:ММ")

    with update_schedule_lock:
        old_credentials = update_schedule.get("credentials")
        if not isinstance(old_credentials, dict):
            old_credentials = {}
        # Старые расписания с общими реквизитами автоматически переносятся на выбранные базы.
        legacy = {
            "username": str(update_schedule.get("username", "")),
            "password": str(update_schedule.get("password", "")),
            "db_password": str(update_schedule.get("db_password", ""))
        }
        credentials = {name: dict(value) for name, value in old_credentials.items()
                       if isinstance(name, str) and isinstance(value, dict)}
        for name in selected_bases:
            previous = credentials.get(name, {})
            supplied = raw_credentials.get(name, {})
            if not isinstance(supplied, dict):
                raise ValueError("Некорректные учётные данные базы " + name)
            username = supplied.get("username", previous.get("username", legacy["username"]))
            password = supplied.get("password", "")
            db_password = supplied.get("db_password", "")
            if not isinstance(username, str) or not isinstance(password, str) or not isinstance(db_password, str):
                raise ValueError("Некорректные учётные данные базы " + name)
            username = username.strip()
            if len(username) > 256 or len(password) > 1024 or len(db_password) > 1024:
                raise ValueError("Слишком длинные учётные данные базы " + name)
            credentials[name] = {
                "username": username or previous.get("username") or legacy["username"],
                "password": password or previous.get("password") or legacy["password"],
                "db_password": db_password or previous.get("db_password") or legacy["db_password"]
            }
        if enabled:
            for name in selected_bases:
                item = credentials.get(name, {})
                if not item.get("username") or not item.get("password"):
                    raise ValueError("Для базы %s укажите пользователя и пароль 1С" % name)
                if not item.get("db_password"):
                    raise ValueError("Для базы %s укажите пароль PostgreSQL" % name)
        update_schedule.update({
            "enabled": enabled, "base": base, "bases": selected_bases,
            "credentials": credentials, "terminate_users": terminate_users,
            "yandex_url": url, "weekday": weekday, "weekly_time": clock_time,
            "next_run": next_weekly_update(weekday, clock_time) if enabled else None,
            "last_result": "Еженедельное расписание сохранено" if enabled else "Автоматическое обновление выключено"
        })
        # Старые общие поля больше не используются после миграции.
        update_schedule.pop("username", None)
        update_schedule.pop("password", None)
        update_schedule.pop("db_password", None)
        save_update_schedule()
    return update_schedule_snapshot()

def download_update_cf(public_url, base):
    api = "https://cloud-api.yandex.net/v1/disk/public/resources"
    query = urlencode({"public_key":public_url})
    headers = {"User-Agent":"1C-Docker-Manager/1.0"}
    with urlopen(Request(api+"?"+query, headers=headers), timeout=30) as response:
        metadata = json.loads(response.read(1024*1024).decode("utf-8"))
    original = str(metadata.get("name",""))
    size = int(metadata.get("size") or 0)
    if not original.lower().endswith(".cf") or size <= 0 or size > 8*1024*1024*1024:
        raise RuntimeError("По ссылке Яндекс Диска должен находиться непустой файл .cf размером до 8 ГБ")
    with urlopen(Request(api+"/download?"+query, headers=headers), timeout=30) as response:
        href = json.loads(response.read(1024*1024).decode("utf-8")).get("href","")
    parsed = urlparse(href)
    if parsed.scheme != "https" or not parsed.hostname: raise RuntimeError("Яндекс Диск вернул некорректную ссылку")
    directory = backup_base_dir(base, "cf"); os.makedirs(directory, exist_ok=True)
    stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", os.path.splitext(os.path.basename(original))[0]).strip("._-")[:140] or "scheduled_update"
    filename = stem + ".cf"
    dest = os.path.join(directory, filename)
    part = dest + "." + secrets.token_hex(6) + ".part"
    count = 0
    try:
        with urlopen(Request(href, headers=headers), timeout=60) as response, open(part,"xb") as output:
            while True:
                chunk = response.read(1024*1024)
                if not chunk: break
                count += len(chunk)
                if count > size or count > 8*1024*1024*1024: raise RuntimeError("Размер скачанного файла превышен")
                output.write(chunk)
            output.flush(); os.fsync(output.fileno())
        if count != size: raise RuntimeError("Файл .cf скачан не полностью")
        os.replace(part,dest); os.chmod(dest,0o640)
    except Exception:
        try: os.unlink(part)
        except OSError: pass
        raise
    return filename, dest

update_runs_lock = threading.Lock()
update_runs = {}

def run_weekly_update_base(base, settings, run_id):
    global update_running
    run = update_runs[run_id]
    lock_info = None
    try:
        if run["cancel"].is_set(): raise RuntimeError("Остановлено пользователем")
        if not cfg.get("docker"): raise RuntimeError("Docker недоступен")
        run["status"] = "Подготовка"
        clusters = parse_rac(rac_call("cluster", "list"))
        cluster = next((x.get("cluster") for x in clusters if x.get("cluster")), None)
        if not cluster: raise RuntimeError("Кластер 1С не найден")
        available = parse_rac(rac_call("infobase", "summary", "list", "--cluster=" + cluster))
        by_name = {(x.get("name") or x.get("Name")): x.get("infobase") for x in available}
        if not by_name.get(base): raise RuntimeError("Информационная база не найдена")
        sessions = parse_rac(rac_call("session", "list", "--cluster=" + cluster))
        active = [x for x in sessions if x.get("infobase") == by_name[base]]
        if active and not settings.get("terminate_users"):
            raise RuntimeError("обнаружены активные сеансы (%d)" % len(active))
        credential = (settings.get("credentials") or {}).get(base, {})
        if not isinstance(credential, dict): credential = {}
        default_user, default_password = effective_base_credentials(
            base, credential.get("username", ""), credential.get("password", ""))
        credential = dict(credential)
        credential["username"], credential["password"] = default_user, default_password
        if settings.get("terminate_users"):
            lock_info = lock_infobase_for_backup(base, {"username": credential.get("username", ""),
                "password": credential.get("password", "")}, keep_sessions_denied=True)
        if run["cancel"].is_set(): raise RuntimeError("Остановлено пользователем")
        run["status"] = "Скачивание .cf"
        filename, path = download_update_cf(settings["yandex_url"], base)
        if run["cancel"].is_set(): raise RuntimeError("Остановлено пользователем")
        command = ["bash", os.path.join(cfg["server_dir"], "import.sh"), base, filename, "cf",
                   credential.get("username", ""), credential.get("password", ""), "",
                   credential.get("db_password", ""), "", "", ""]
        env = os.environ.copy()
        env["DOCKER"] = " ".join(cfg["docker"])
        run["status"] = "Обновление"
        with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as stdout_file, tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as stderr_file:
            proc = subprocess.Popen(command, cwd=cfg["server_dir"], env=env, stdout=stdout_file,
                stderr=stderr_file, text=True, errors="replace", start_new_session=True)
            run["process"] = proc
            while proc.poll() is None:
                if run["cancel"].wait(1):
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                        proc.wait(timeout=10)
                    except Exception:
                        try: os.killpg(proc.pid, signal.SIGKILL)
                        except Exception: proc.kill()
                        proc.wait()
                    raise RuntimeError("Остановлено пользователем")
            stdout_file.seek(0)
            stderr_file.seek(0)
            stdout = stdout_file.read()
            stderr = stderr_file.read()
            if stdout: print("[%s] %s" % (base, stdout[-12000:]), flush=True)
            if stderr: print("[%s] %s" % (base, stderr[-6000:]), flush=True)
            if proc.returncode:
                raise RuntimeError("скрипт завершился с кодом %d: %s" % (proc.returncode, (stderr or stdout)[-1500:]))
        run["result"] = "Обновление успешно завершено"
        run["status"] = "Завершено"
    except Exception as e:
        run["result"] = str(e)
        run["status"] = "Остановлено" if run["cancel"].is_set() else "Ошибка"
    finally:
        run["process"] = None
        if lock_info:
            try: unlock_infobase_after_backup(base, lock_info)
            except Exception as e:
                run["result"] = (run.get("result") or "") + "; НЕ УДАЛОСЬ СНЯТЬ БЛОКИРОВКУ: " + str(e)
                run["status"] = "Ошибка"
        with update_schedule_lock:
            update_schedule["last_run"] = time.time()
            update_schedule["last_result"] = "%s: %s" % (base, run.get("result", run["status"]))
            save_update_schedule()
        run["finished_at"] = time.time()
        with update_runs_lock:
            update_running = any(x.get("status") not in ("Завершено", "Остановлено", "Ошибка") for x in update_runs.values())

def automatic_update_loop():
    global update_running
    while True:
        time.sleep(5)
        with update_schedule_lock:
            due = bool(update_schedule.get("enabled") and update_schedule.get("next_run") and time.time() >= update_schedule["next_run"])
            if not due or update_running or backup_running: continue
            settings = dict(update_schedule)
            bases = list(dict.fromkeys(settings.get("bases") or ([settings.get("base")] if settings.get("base") else [])))
            update_schedule["next_run"] = next_weekly_update(update_schedule["weekday"], update_schedule["weekly_time"])
            save_update_schedule()
        started = []
        with update_runs_lock:
            for base in bases:
                run_id = secrets.token_urlsafe(12)
                update_runs[run_id] = {"id": run_id, "base": base, "status": "Ожидает запуска",
                    "result": "", "started_at": time.time(), "finished_at": None,
                    "process": None, "cancel": threading.Event()}
                started.append((base, run_id))
            update_running = bool(started)
        for base, run_id in started:
            threading.Thread(target=run_weekly_update_base, args=(base, settings, run_id),
                daemon=True, name="update-" + base).start()

backup_runs_lock = threading.Lock()
backup_runs = {}

def run_backup_base(base, monthly_run, maximum, run_id):
    global backup_running
    run = backup_runs[run_id]
    lock_info = None
    try:
        if run["cancel"].is_set(): raise RuntimeError("Остановлено пользователем")
        run["status"] = "Подготовка"
        backup_env = os.environ.copy()
        backup_env["DOCKER"] = " ".join(cfg["docker"])
        with backup_schedule_lock:
            credential = dict((backup_schedule.get("credentials") or {}).get(base, {}))
        default_user, default_password = effective_base_credentials(
            base, credential.get("username", ""), credential.get("password", ""))
        credential["username"], credential["password"] = default_user, default_password
        lock_info = lock_infobase_for_backup(base, credential)
        if run["cancel"].is_set(): raise RuntimeError("Остановлено пользователем")
        command = ["bash", os.path.join(cfg["server_dir"], "backup.sh"), base,
                   credential.get("username", ""), credential.get("password", "")]
        run["status"] = "Выгрузка .dt"
        with tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as stdout_file, tempfile.TemporaryFile(mode="w+t", encoding="utf-8") as stderr_file:
            proc = subprocess.Popen(command, cwd=cfg["server_dir"], env=backup_env, stdout=stdout_file,
                stderr=stderr_file, text=True, errors="replace", start_new_session=True)
            run["process"] = proc
            while proc.poll() is None:
                if run["cancel"].wait(1):
                    try:
                        os.killpg(proc.pid, signal.SIGTERM)
                        proc.wait(timeout=10)
                    except Exception:
                        try: os.killpg(proc.pid, signal.SIGKILL)
                        except Exception: proc.kill()
                        proc.wait()
                    raise RuntimeError("Остановлено пользователем")
            stdout_file.seek(0)
            stderr_file.seek(0)
            stdout, stderr = stdout_file.read(), stderr_file.read()
        if stdout: print("[%s] %s" % (base, stdout[-12000:]), flush=True)
        if stderr: print("[%s] %s" % (base, stderr[-6000:]), flush=True)
        if proc.returncode:
            raise RuntimeError("backup.sh завершился с кодом %d: %s" % (proc.returncode, (stderr or stdout)[-1500:]))
        if run["cancel"].is_set(): raise RuntimeError("Остановлено пользователем")
        if monthly_run:
            monthly_path = move_to_monthly(base)
            run["result"] = "Месячная копия сохранена: " + monthly_path
        else:
            prune_regular_backups(base, maximum)
            run["result"] = "Резервная копия успешно создана"
        run["status"] = "Завершено"
    except Exception as e:
        run["result"] = str(e)
        run["status"] = "Остановлено" if run["cancel"].is_set() else "Ошибка"
    finally:
        run["process"] = None
        if lock_info:
            try: unlock_infobase_after_backup(base, lock_info)
            except Exception as e:
                run["result"] = (run.get("result") or "") + "; НЕ УДАЛОСЬ СНЯТЬ БЛОКИРОВКУ: " + str(e)
                run["status"] = "Ошибка"
        with backup_schedule_lock:
            backup_schedule["last_run"] = time.time()
            backup_schedule["last_result"] = "%s (%s): %s" % (base, "месячная" if monthly_run else "ежедневная",
                run.get("result", run["status"]))
            save_backup_schedule()
        with backup_runs_lock:
            backup_running = any(x.get("status") not in ("Завершено", "Остановлено", "Ошибка") for x in backup_runs.values())

def automatic_backup_loop():
    global backup_running
    while True:
        time.sleep(10)
        now = time.time()
        with backup_schedule_lock:
            daily_due = bool(backup_schedule.get("enabled") and backup_schedule.get("next_run")
                             and now >= backup_schedule["next_run"])
            monthly_due = bool(backup_schedule.get("monthly_enabled") and backup_schedule.get("monthly_next_run")
                               and now >= backup_schedule["monthly_next_run"])
            if (not daily_due and not monthly_due) or update_running:
                continue
            monthly_run = monthly_due
            if daily_due:
                backup_schedule["next_run"] = next_daily_backup(backup_schedule.get("daily_time", "02:00"))
            if monthly_due:
                backup_schedule["monthly_next_run"] = next_monthly_backup()
            maximum = int(backup_schedule.get("max_backups", 10))
            requested_bases = list(backup_schedule.get("selected_bases") or [])
            disabled_key = "disabled_monthly_bases" if monthly_run else "disabled_daily_bases"
            disabled = set(backup_schedule.get(disabled_key) or [])
            save_backup_schedule()
        if not cfg.get("docker"):
            with backup_schedule_lock:
                backup_schedule["last_result"] = "Ошибка автоматического бэкапа: Docker недоступен"
                save_backup_schedule()
            continue
        command = cfg["docker"] + ["exec", "onec-server", "bash", "-lc", RAC["infobases"]]
        try:
            result = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=60)
            if result.returncode:
                raise RuntimeError((result.stderr or result.stdout).strip() or "не удалось получить список баз 1С")
            available = {item.get("name") or item.get("Name") for item in parse_rac(result.stdout)}
            bases = [name for name in requested_bases if name in available and name not in disabled]
        except Exception as e:
            with backup_schedule_lock:
                backup_schedule["last_result"] = "Ошибка автоматического бэкапа: " + str(e)
                save_backup_schedule()
            continue
        if not bases:
            with backup_schedule_lock:
                backup_schedule["last_result"] = "Нет выбранных доступных баз для резервного копирования"
                save_backup_schedule()
            continue
        started = []
        with backup_runs_lock:
            active_pairs = {(x["base"], x["kind"]) for x in backup_runs.values()
                if x.get("status") not in ("Завершено", "Остановлено", "Ошибка")}
            kind = "monthly" if monthly_run else "daily"
            for base in bases:
                if (base, kind) in active_pairs: continue
                run_id = secrets.token_urlsafe(12)
                backup_runs[run_id] = {"id": run_id, "base": base, "kind": kind,
                    "status": "Ожидает запуска", "result": "", "started_at": time.time(),
                    "process": None, "cancel": threading.Event()}
                started.append((base, run_id))
            backup_running = any(x.get("status") not in ("Завершено", "Остановлено", "Ошибка") for x in backup_runs.values())
        for base, run_id in started:
            threading.Thread(target=run_backup_base, args=(base, monthly_run, maximum, run_id),
                daemon=True, name="backup-" + base).start()


def main():
    ap = argparse.ArgumentParser(description="Менеджер контейнеров 1С")
    ap.add_argument("--server-dir", default=os.path.join(HERE, "..", "1c-server"))
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--host", default=None, help="адрес прослушивания (по умолчанию LAN IPv4 сервера; 127.0.0.1 — только локально)")
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    lan_ip = server_lan_ip()
    bind_host = a.host or lan_ip
    allowed_hosts = {"127.0.0.1", "localhost", socket.gethostname().lower(), lan_ip.lower()}
    if bind_host not in ("0.0.0.0", "::"):
        allowed_hosts.add(bind_host.lower())
    cfg.update(server_dir=os.path.abspath(a.server_dir),
               token="", docker=detect_docker(),
               bind_host=bind_host, allowed_hosts=allowed_hosts)
    configure_docker(cfg)
    load_backup_schedule()
    load_update_schedule()
    migrate_legacy_backups()
    threading.Thread(target=automatic_backup_loop, daemon=True, name="automatic-backups").start()
    threading.Thread(target=automatic_update_loop, daemon=True, name="automatic-updates").start()
    threading.Thread(target=hourly_container_history_loop, daemon=True, name="container-history").start()
    from manager.api.handler import H
    try:
        srv = ThreadingHTTPServer((bind_host, a.port), H)
    except OSError as e:
        print("Не удалось запустить веб-панель на порту %d: %s" % (a.port, e), file=sys.stderr)
        print("Возможно, другая копия панели уже работает. Остановите её или выберите другой порт через --port.", file=sys.stderr)
        return 2
    link_host = lan_ip if bind_host in ("0.0.0.0", "::") else bind_host
    if ":" in link_host and not link_host.startswith("["):
        link_host = "[" + link_host + "]"
    url = "http://%s:%d/" % (link_host, a.port)
    print("Менеджер 1С запущен на %s:%d. Откройте в браузере:\n  %s" % (bind_host, a.port, url))
    print("При первом открытии задайте пароль администратора веб-панели.")
    print("Docker: %s" % (" ".join(cfg["docker"]) if cfg["docker"] else "НЕДОСТУПЕН (см. подсказку в панели)"))
    print("Остановка: Ctrl+C")
    if not a.no_browser:
        threading.Timer(0.7, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nОстановлено")


if __name__ == "__main__":
    raise SystemExit(main())
