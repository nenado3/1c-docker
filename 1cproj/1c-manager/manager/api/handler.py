"""HTTP-обработчик. Предметные функции импортируются из manager.core."""
from manager.core import *
from manager.api.routes import api_get
from manager.services.actions import do_action

class H(BaseHTTPRequestHandler):
    server_version = "1CManager"

    def log_message(self, *a):
        pass

    def _send(self, code, data, ctype="application/json; charset=utf-8", extra=None):
        body = data if isinstance(data, bytes) else json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _valid_host(self):
        try:
            host = urlparse("//" + (self.headers.get("Host") or "")).hostname
        except ValueError:
            return False
        return bool(host and host.lower() in cfg.get("allowed_hosts", set()))

    def _auth(self, q):
        if not self._valid_host():
            return False
        tok = self.headers.get("X-Token")
        # Ссылки на скачивание файлов используют query-параметр, поскольку обычный <a> не может задать X-Token.
        if not tok and urlparse(self.path).path == "/download":
            tok = q.get("token", [""])[0]
        return valid_auth_token(tok)

    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if not self._valid_host():
            return self._send(403, {"error": "доступ запрещён"})
        if u.path == "/login":
            html = open(os.path.join(HERE, "pages", "login.html"), "rb").read()
            return self._send(200, html, "text/html; charset=utf-8")
        if u.path == "/":
            html = open(os.path.join(HERE, "pages", "index.html"), "rb").read()
            return self._send(200, html, "text/html; charset=utf-8")
        if u.path == "/api/auth/status":
            return self._send(200, auth_status())
        if not self._auth(q):
            return self._send(401, {"error": "требуется авторизация"})
        try:
            if u.path == "/api/base_descriptions":
                return self._send(200, {"items": load_base_descriptions()})
            if u.path == "/api/base_publications":
                return self._send(200, {"items": load_base_publication_names()})
            if u.path == "/api/base_credentials":
                name = str(q.get("name", [""])[0] or "").strip()
                if not NAME_RE.fullmatch(name):
                    return self._send(400, {"error": "укажите корректное имя информационной базы"})
                item = get_base_credentials(name)
                return self._send(200, {"name": name, "username": item.get("username", ""),
                                        "password": item.get("password", ""),
                                        "has_password": bool(item.get("password")),
                                        "db_username": item.get("db_username", ""),
                                        "db_password": item.get("db_password", ""),
                                        "has_db_password": bool(item.get("db_password"))})
            if u.path == "/download":
                kind, name = q.get("dir", [""])[0], q.get("name", [""])[0]
                # name может быть с вложенными папками (backup просматриваются на веб целиком);
                # защита от выхода за пределы каталога — normpath + проверка префикса
                if kind != "backups" or not name or name.startswith(".") or "\x00" in name:
                    return self._send(400, {"error": "недопустимый запрос"})
                base = os.path.realpath(data_dir(kind))
                p = os.path.normpath(os.path.join(base, name))
                if not (p == base or p.startswith(base + os.sep)):
                    return self._send(400, {"error": "недопустимый путь"})
                # Не разрешаем обход каталога через символьные ссылки внутри backup.
                p = os.path.realpath(p)
                if not (p == base or p.startswith(base + os.sep)):
                    return self._send(400, {"error": "недопустимый путь"})
                if not os.path.isfile(p):
                    return self._send(404, {"error": "файл не найден"})
                # отдаём чанками: .dt бывает в несколько ГБ, целиком в память его читать нельзя
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(os.path.getsize(p)))
                self.send_header("Content-Disposition",
                                 "attachment; filename*=UTF-8''%s" % quote(os.path.basename(p)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                with open(p, "rb") as f:
                    shutil.copyfileobj(f, self.wfile, 1024 * 1024)
                return
            res = api_get(u.path, q)
            if res is None:
                return self._send(404, {"error": "не найдено"})
            return self._send(200, res)
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:
            return self._send(500, {"error": str(e)})

    def do_POST(self):
        u = urlparse(self.path)
        if not self._valid_host():
            return self._send(403, {"error": "доступ запрещён"})
        try:
            n = int(self.headers.get("Content-Length") or 0)
            if u.path in ("/api/auth/setup", "/api/auth/login", "/api/auth/logout"):
                if n <= 0 or n > 4096:
                    return self._send(400, {"error": "некорректный запрос авторизации"})
                payload = json.loads(self.rfile.read(n).decode("utf-8"))
                result = auth_public_post(u.path, payload, self.client_address[0])
                return self._send(200, result)
            if not self._auth({}):
                return self._send(401, {"error": "требуется авторизация"})
            if u.path == "/api/base_descriptions":
                if n <= 0 or n > 4096:
                    return self._send(400, {"error": "некорректный запрос описания базы"})
                payload = json.loads(self.rfile.read(n).decode("utf-8"))
                return self._send(200, save_base_description(payload.get("name"), payload.get("description", "")))
            if u.path == "/api/base_publications":
                if n <= 0 or n > 4096:
                    return self._send(400, {"error": "некорректный запрос имени веб-публикации"})
                payload = json.loads(self.rfile.read(n).decode("utf-8"))
                return self._send(200, save_base_publication_name(payload.get("name"), payload.get("publication_name", "")))
            if u.path == "/api/base_credentials":
                if n <= 0 or n > 8192:
                    return self._send(400, {"error": "некорректный запрос учётных данных базы"})
                payload = json.loads(self.rfile.read(n).decode("utf-8"))
                return self._send(200, save_base_credentials(
                    payload.get("name"), payload.get("username", ""), payload.get("password", ""),
                    payload.get("clear_password") is True, payload.get("db_username", ""),
                    payload.get("db_password", ""), payload.get("clear_db_password") is True))
            if u.path == "/api/yandex_dt":
                if n <= 0 or n > 8192:
                    return self._send(400, {"error": "передайте ссылку на публичный файл Яндекс Диска"})
                try:
                    payload = json.loads(self.rfile.read(n).decode("utf-8"))
                except Exception:
                    return self._send(400, {"error": "не удалось прочитать ссылку"})
                ib = str(payload.get("ib", "")).strip()
                if not NAME_RE.fullmatch(ib):
                    return self._send(400, {"error": "сначала выберите информационную базу"})
                public_url = str(payload.get("url", "")).strip()
                parsed = urlparse(public_url)
                allowed_hosts = {"disk.yandex.ru", "yadi.sk", "disk.yandex.com",
                                 "disk.yandex.kz", "disk.yandex.com.tr"}
                if (parsed.scheme != "https" or (parsed.hostname or "").lower() not in allowed_hosts
                        or not parsed.path.startswith(("/d/", "/i/")) or parsed.username or parsed.password):
                    return self._send(400, {"error": "укажите публичную HTTPS-ссылку Яндекс Диска (например, https://disk.yandex.ru/d/…)"})
                api_base = "https://cloud-api.yandex.net/v1/disk/public/resources"
                query = urlencode({"public_key": public_url})
                request = Request(api_base + "?" + query, headers={"User-Agent": "1C-Docker-Manager/1.0"})
                with urlopen(request, timeout=30) as response:
                    metadata = json.loads(response.read(1024 * 1024).decode("utf-8"))
                original_name = str(metadata.get("name", ""))
                if not original_name.lower().endswith(".dt"):
                    return self._send(400, {"error": "по ссылке найден файл «%s», нужен файл .dt" % (original_name or "без имени")})
                size = int(metadata.get("size") or 0)
                max_size = 8 * 1024 * 1024 * 1024
                if size <= 0 or size > max_size:
                    return self._send(413, {"error": "размер файла по ссылке должен быть от 1 байта до 8 ГБ"})
                request = Request(api_base + "/download?" + query,
                                  headers={"User-Agent": "1C-Docker-Manager/1.0"})
                with urlopen(request, timeout=30) as response:
                    download_info = json.loads(response.read(1024 * 1024).decode("utf-8"))
                href = str(download_info.get("href", ""))
                href_info = urlparse(href)
                if href_info.scheme != "https" or not href_info.hostname:
                    return self._send(502, {"error": "Яндекс Диск вернул некорректную ссылку скачивания"})
                safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", os.path.splitext(os.path.basename(original_name))[0]).strip("._-")
                safe_name = ((safe_stem[:150] or "yandex_archive") + ".dt")
                dest_dir = backup_base_dir(ib, "dt")
                os.makedirs(dest_dir, exist_ok=True)
                dest = os.path.join(dest_dir, safe_name)
                part = os.path.join(dest_dir, ".yandex-" + secrets.token_hex(8) + ".part")
                downloaded = 0
                try:
                    with urlopen(Request(href, headers={"User-Agent": "1C-Docker-Manager/1.0"}), timeout=60) as response:
                        with open(part, "xb") as output:
                            while True:
                                chunk = response.read(1024 * 1024)
                                if not chunk:
                                    break
                                downloaded += len(chunk)
                                if downloaded > max_size or downloaded > size:
                                    raise ValueError("размер скачанного файла превышает размер, указанный Яндекс Диском")
                                output.write(chunk)
                            output.flush()
                            os.fsync(output.fileno())
                    if downloaded != size:
                        raise ValueError("файл скачан не полностью: получено %s из %s байт" % (downloaded, size))
                    os.replace(part, dest)
                    os.chmod(dest, 0o666)
                except Exception:
                    try: os.unlink(part)
                    except OSError: pass
                    raise
                return self._send(200, {"filename": safe_name, "size": downloaded,
                                        "kind": "dt", "path": dest, "ib": ib, "source": "yandex"})
            if u.path == "/api/yandex_cf":
                if n <= 0 or n > 8192:
                    return self._send(400, {"error": "передайте ссылку на публичный файл Яндекс Диска"})
                try:
                    payload = json.loads(self.rfile.read(n).decode("utf-8"))
                except Exception:
                    return self._send(400, {"error": "не удалось прочитать ссылку"})
                ib = str(payload.get("ib", "")).strip()
                if not NAME_RE.fullmatch(ib):
                    return self._send(400, {"error": "сначала выберите информационную базу"})
                public_url = str(payload.get("url", "")).strip()
                parsed = urlparse(public_url)
                allowed_hosts = {"disk.yandex.ru", "yadi.sk", "disk.yandex.com",
                                 "disk.yandex.kz", "disk.yandex.com.tr"}
                if (parsed.scheme != "https" or (parsed.hostname or "").lower() not in allowed_hosts
                        or not parsed.path.startswith(("/d/", "/i/")) or parsed.username or parsed.password):
                    return self._send(400, {"error": "укажите публичную HTTPS-ссылку Яндекс Диска (например, https://disk.yandex.ru/d/…)"})
                api_base = "https://cloud-api.yandex.net/v1/disk/public/resources"
                query = urlencode({"public_key": public_url})
                request = Request(api_base + "?" + query, headers={"User-Agent": "1C-Docker-Manager/1.0"})
                with urlopen(request, timeout=30) as response:
                    metadata = json.loads(response.read(1024 * 1024).decode("utf-8"))
                original_name = str(metadata.get("name", ""))
                if not original_name.lower().endswith(".cf"):
                    return self._send(400, {"error": "по ссылке найден файл «%s», нужен файл .cf" % (original_name or "без имени")})
                size = int(metadata.get("size") or 0)
                max_size = 8 * 1024 * 1024 * 1024
                if size <= 0 or size > max_size:
                    return self._send(413, {"error": "размер файла по ссылке должен быть от 1 байта до 8 ГБ"})
                request = Request(api_base + "/download?" + query,
                                  headers={"User-Agent": "1C-Docker-Manager/1.0"})
                with urlopen(request, timeout=30) as response:
                    download_info = json.loads(response.read(1024 * 1024).decode("utf-8"))
                href = str(download_info.get("href", ""))
                href_info = urlparse(href)
                if href_info.scheme != "https" or not href_info.hostname:
                    return self._send(502, {"error": "Яндекс Диск вернул некорректную ссылку скачивания"})
                safe_stem = re.sub(r"[^A-Za-z0-9_.-]+", "_", os.path.splitext(os.path.basename(original_name))[0]).strip("._-")
                safe_name = ((safe_stem[:150] or "yandex_config") + ".cf")
                dest_dir = backup_base_dir(ib, "cf")
                os.makedirs(dest_dir, exist_ok=True)
                dest = os.path.join(dest_dir, safe_name)
                part = os.path.join(dest_dir, ".yandex-" + secrets.token_hex(8) + ".part")
                downloaded = 0
                try:
                    with urlopen(Request(href, headers={"User-Agent": "1C-Docker-Manager/1.0"}), timeout=60) as response:
                        with open(part, "xb") as output:
                            while True:
                                chunk = response.read(1024 * 1024)
                                if not chunk:
                                    break
                                downloaded += len(chunk)
                                if downloaded > max_size or downloaded > size:
                                    raise ValueError("размер скачанного файла превышает размер, указанный Яндекс Диском")
                                output.write(chunk)
                            output.flush()
                            os.fsync(output.fileno())
                    if downloaded != size:
                        raise ValueError("файл скачан не полностью: получено %s из %s байт" % (downloaded, size))
                    os.replace(part, dest)
                    os.chmod(dest, 0o666)
                except Exception:
                    try: os.unlink(part)
                    except OSError: pass
                    raise
                return self._send(200, {"filename": safe_name, "size": downloaded,
                                        "kind": "cf", "path": dest, "ib": ib, "source": "yandex"})
            if u.path == "/api/upload":
                if n <= 0:
                    return self._send(400, {"error": "загружаемый файл пуст"})
                if n > 8 * 1024 * 1024 * 1024:
                    return self._send(413, {"error": "размер файла .dt/.cf не должен превышать 8 ГБ"})
                filename = parse_qs(u.query).get("name", [""])[0]
                filename = os.path.basename(filename).strip()
                if (not re.fullmatch(r"[A-Za-z0-9_.-]{1,176}\.(dt|cf)", filename, re.I)
                        or filename.startswith(".")):
                    return self._send(400, {"error": "разрешены только файлы .dt и .cf (имя до 180 символов)"})
                ext = filename.rsplit(".", 1)[1].lower()
                ib = parse_qs(u.query).get("ib", [""])[0]
                if not NAME_RE.fullmatch(ib):
                    return self._send(400, {"error": "не указана корректная информационная база"})
                # .dt и .cf хранятся отдельно для каждой информационной базы.
                # затем атомарно заменяем целевой: оборванная загрузка не уничтожит старую копию.
                safe_name = filename
                dest_dir = backup_base_dir(ib, ext)
                dest = os.path.join(dest_dir, safe_name)
                part = os.path.join(dest_dir, ".upload-" + secrets.token_hex(8) + ".part")
                remaining = n
                try:
                    with open(part, "xb") as f:
                        while remaining:
                            chunk = self.rfile.read(min(1024 * 1024, remaining))
                            if not chunk:
                                raise ValueError("соединение прервано во время загрузки")
                            f.write(chunk); remaining -= len(chunk)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(part, dest)
                    os.chmod(dest, 0o666)
                except Exception:
                    try: os.unlink(part)
                    except OSError: pass
                    raise
                return self._send(200, {"filename": safe_name, "size": n, "kind": ext, "path": dest, "backup_dir": dest_dir, "ib": ib})
            if u.path == "/api/upload_license":
                if n <= 0 or n > 50 * 1024 * 1024:
                    return self._send(413, {"error": "размер файла лицензии должен быть от 1 байта до 50 МБ"})
                filename = os.path.basename(parse_qs(u.query).get("name", [""])[0]).strip()
                if not re.fullmatch(r"[A-Za-z0-9_.-]{1,176}\.lic", filename, re.I) or filename.startswith("."):
                    return self._send(400, {"error": "выберите файл лицензии с расширением .lic"})
                dest_dir = data_dir("licenses")
                os.makedirs(dest_dir, exist_ok=True)
                dest = os.path.join(dest_dir, filename)
                part = os.path.join(dest_dir, ".license-upload-" + secrets.token_hex(8) + ".part")
                remaining = n
                try:
                    with open(part, "xb") as f:
                        while remaining:
                            chunk = self.rfile.read(min(1024 * 1024, remaining))
                            if not chunk:
                                raise ValueError("соединение прервано во время загрузки лицензии")
                            f.write(chunk); remaining -= len(chunk)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(part, dest)
                    os.chmod(dest, 0o666)
                except Exception:
                    try: os.unlink(part)
                    except OSError: pass
                    raise
                return self._send(200, {"filename": filename, "size": n, "path": dest})
            if u.path == "/api/upload_pg_dump":
                if n <= 0 or n > 8 * 1024 * 1024 * 1024:
                    return self._send(413, {"error": "размер файла должен быть от 1 байта до 8 ГБ"})
                filename = os.path.basename(parse_qs(u.query).get("name", [""])[0]).strip()
                if not re.fullmatch(r"[A-Za-z0-9_.-]{1,176}\.dump", filename, re.I) or filename.startswith("."):
                    return self._send(400, {"error": "разрешены только файлы .dump"})
                db = parse_qs(u.query).get("db", [""])[0]
                if not NAME_RE.fullmatch(db):
                    return self._send(400, {"error": "сначала выберите целевую базу PostgreSQL"})
                dest_dir = backup_base_dir(db, "pg")
                dest = os.path.join(dest_dir, filename)
                part = os.path.join(dest_dir, ".upload-" + secrets.token_hex(8) + ".part")
                remaining = n
                try:
                    with open(part, "xb") as f:
                        while remaining:
                            chunk = self.rfile.read(min(1024 * 1024, remaining))
                            if not chunk:
                                raise ValueError("соединение прервано во время загрузки")
                            f.write(chunk); remaining -= len(chunk)
                        f.flush()
                        os.fsync(f.fileno())
                    os.replace(part, dest)
                    os.chmod(dest, 0o666)
                except Exception:
                    try: os.unlink(part)
                    except OSError: pass
                    raise
                return self._send(200, {"filename": filename, "size": n, "path": dest})
            if u.path == "/api/upload_dist":
                target = parse_qs(u.query).get("target", [""])[0]
                if target not in ("server", "postgres"):
                    return self._send(400, {"error": "недопустимый каталог"})
                if n <= 0 or n > 4 * 1024 * 1024 * 1024:
                    return self._send(413, {"error": "размер файла должен быть от 1 байта до 4 ГБ"})
                filename = os.path.basename(parse_qs(u.query).get("name", [""])[0]).strip()
                if (not filename or filename.startswith(".") or len(filename) > 180 or
                        any(ord(c) < 32 for c in filename) or
                        os.path.splitext(filename)[1].lower() not in (".run", ".deb")):
                    return self._send(400, {"error": "разрешены только файлы .run и .deb"})
                d = os.path.join(project("server"), "server" if target == "server" else "postgres", "dist")
                os.makedirs(d, exist_ok=True)
                dest = os.path.join(d, filename)
                part = os.path.join(d, ".dist-upload-" + secrets.token_hex(8) + ".part")
                remaining = n
                try:
                    with open(part, "wb") as f:
                        while remaining:
                            chunk = self.rfile.read(min(1024 * 1024, remaining))
                            if not chunk:
                                raise ValueError("соединение прервано во время загрузки")
                            f.write(chunk); remaining -= len(chunk)
                    os.replace(part, dest)
                    os.chmod(dest, 0o644)
                except Exception:
                    try: os.unlink(part)
                    except OSError: pass
                    raise
                return self._send(200, {"filename": filename, "size": n, "dir": d})
            if n > 100000:
                return self._send(413, {"error": "слишком большой запрос"})
            body = json.loads(self.rfile.read(n) or b"{}")
            if u.path == "/api/files_manage":
                return self._send(200, manage_backup_files(body))
            if u.path == "/api/settings":
                return self._send(200, save_settings(body))
            if u.path == "/api/backup_schedule":
                return self._send(200, save_backup_schedule_request(body))
            if u.path == "/api/update_schedule":
                return self._send(200, save_update_schedule_request(body))
            if u.path == "/api/stop_automation":
                return self._send(200, stop_automation_request(body))
            if u.path != "/api/action":
                return self._send(404, {"error": "не найдено"})
            if not cfg["docker"] and body.get("action") in ("container_op", "compose_op", "infobase_create", "infobase_drop", "session_kill", "session_kill_many", "import_file", "start_server_with_dt", "restore_pg_dump", "postgres_create_admin", "postgres_update_role", "postgres_drop_role", "postgres_drop_db", "backup_pg", "set_memory", "recreate_server", "license_server_activate", "license_distribution_allow", "apache_op", "web_publish", "web_delete"):
                return self._send(400, {"error": "Docker недоступен для этого пользователя"})
            return self._send(200, {"job": do_action(body)})
        except PermissionError as e:
            return self._send(403, {"error": str(e)})
        except ValueError as e:
            return self._send(400, {"error": str(e)})
        except Exception as e:
            return self._send(500, {"error": str(e)})
