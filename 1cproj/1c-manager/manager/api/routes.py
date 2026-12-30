"""Маршруты чтения API менеджера 1С."""
from manager.core import *

def api_get(path, q):
    if path == "/api/settings":
        return settings_snapshot()
    if path == "/api/backup_schedule":
        return backup_schedule_snapshot()
    if path == "/api/update_schedule":
        return update_schedule_snapshot()
    if path == "/api/backup_bases":
        r = dk("exec", "onec-server", "bash", "-lc", RAC["infobases"])
        if r.returncode:
            raise ValueError((r.stderr or r.stdout).strip() or "не удалось получить список баз")
        names = []
        for item in parse_rac(r.stdout):
            name = item.get("name") or item.get("Name")
            if name and NAME_RE.fullmatch(name):
                names.append(name)
                # Создаём структуру каталогов для каждой уже существующей ИБ.
                backup_base_dir(name)
        return {"items": sorted(set(names), key=str.lower)}
    if path == "/api/browse_dirs":
        requested = q.get("path", [os.path.expanduser("~")])[0]
        if len(requested) > 1000 or any(ord(ch) < 32 for ch in requested):
            raise ValueError("недопустимый путь к каталогу")
        current = os.path.abspath(os.path.expanduser(requested or "~"))
        if not os.path.isdir(current):
            raise ValueError("каталог не найден или недоступен: " + current)
        dirs = []
        try:
            entries = sorted(os.scandir(current), key=lambda e: e.name.lower())
            for entry in entries:
                if entry.name.startswith(".") or entry.is_symlink():
                    continue
                try:
                    if entry.is_dir(follow_symlinks=False):
                        dirs.append({"name": entry.name, "path": entry.path})
                except OSError:
                    continue
        except OSError as e:
            raise ValueError("не удалось прочитать каталог: " + str(e))
        parent = os.path.dirname(current) if current != os.path.dirname(current) else None
        return {"path": current, "parent": parent, "dirs": dirs}
    if path == "/api/build_info":
        env = read_env(cfg["server_dir"])
        result = {"configured_version": env.get("ONEC_VERSION", ""),
                  "server_memory_limit": env.get("SERVER_MEMORY_LIMIT", "0"),
                  "postgres_memory_limit": env.get("POSTGRES_MEMORY_LIMIT", "0"),
                  "images": [], "error": None}
        if not cfg["docker"]:
            result["error"] = "Docker недоступен"
            return result
        for container_name, label in (("onec-server", "Сервер 1С"), ("onec-postgres", "PostgreSQL")):
            item = {"name": label, "container": container_name, "status": "не создан",
                    "image": "", "image_id": "", "created": "", "size": ""}
            try:
                cr = dk("inspect", container_name)
                if cr.returncode == 0:
                    ci = json.loads(cr.stdout)[0]
                    item["status"] = (ci.get("State") or {}).get("Status", "неизвестно")
                    item["image"] = (ci.get("Config") or {}).get("Image", "")
                    item["image_id"] = ci.get("Image", "")
                    ir = dk("image", "inspect", item["image"])
                    if ir.returncode == 0:
                        ii = json.loads(ir.stdout)[0]
                        item["created"] = ii.get("Created", "")
                        size = ii.get("Size")
                        item["size"] = ("%.1f ГБ" % (size / 1073741824.0)) if isinstance(size, (int, float)) else ""
                        item["image_id"] = ii.get("Id", item["image_id"])
                elif "No such" not in (cr.stderr or ""):
                    item["error"] = (cr.stderr or cr.stdout).strip()
            except Exception as e:
                item["error"] = str(e)
            result["images"].append(item)
        return result
    if path == "/api/status":
        return {"docker": bool(cfg["docker"]), "docker_cmd": " ".join(cfg["docker"] or []),
                "server_dir": cfg["server_dir"], "server_ok": os.path.isdir(cfg["server_dir"])}
    if path == "/api/apache_status":
        r = dk("exec", "onec-server", "bash", "-lc",
               "ps -eo comm=,stat= | awk '$1 == \"apache2\" || $1 == \"httpd\" { if ($2 !~ /^Z/) found=1 } END { exit !found }' && echo running || echo stopped")
        if r.returncode != 0:
            return {"error": (r.stderr or r.stdout).strip() or "не удалось проверить Apache"}
        return {"running": r.stdout.strip().splitlines()[-1:] == ["running"]}
    if path == "/api/web_status":
        r = dk("exec", "onec-server", "bash", "-lc",
               "find /var/www/onec -mindepth 2 -maxdepth 2 -type f -name default.vrd -printf '%h\\n' 2>/dev/null")
        if r.returncode != 0:
            return {"error": (r.stderr or r.stdout).strip() or "не удалось проверить веб-публикации", "published": []}
        names = [os.path.basename(x.strip()) for x in r.stdout.splitlines() if x.strip()]
        checks = {}
        for name in names:
            # Проверяем не только наличие default.vrd, но и реальный HTTP-ответ веб-публикации.
            url = "http://127.0.0.1/" + quote(name) + "/"
            try:
                probe = subprocess.run(["curl", "-L", "-sS", "-o", "/dev/null", "-w", "%{http_code}",
                                        "--max-time", "4", url],
                                       capture_output=True, text=True, errors="replace", timeout=5)
                code = (probe.stdout or "").strip()
                # Любой штатный HTTP 3xx (включая 301) — это ответ веб-сервера,
                # а не ошибка недоступности публикации.
                checks[name] = {"available": probe.returncode == 0 and (code[:1] in ("2", "3")),
                                "redirect": probe.returncode == 0 and code[:1] == "3",
                                "http_code": code or None,
                                "error": (probe.stderr or "").strip() or None}
            except Exception as e:
                checks[name] = {"available": False, "http_code": None, "error": str(e)}
        return {"published": names, "checks": checks, "host_ip": server_lan_ip()}
    if path == "/api/containers":
        r = dk("ps", "-a", "--filter", "name=onec-", "--format", "{{json .}}")
        items = []
        for line in r.stdout.splitlines():
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if d.get("Names") in CONTAINERS:
                items.append({"name": d["Names"], "state": d.get("State", ""), "status": d.get("Status", ""),
                              "image": d.get("Image", ""), "ports": d.get("Ports", "")})
        return {"containers": sorted(items, key=lambda x: x["name"])}
    if path == "/api/container_stats":
        return {"items": collect_container_stats()}
    if path == "/api/container_history":
        day = q.get("date", [""])[0]
        try:
            datetime.strptime(day, "%Y-%m-%d")
        except ValueError:
            raise ValueError("укажите дату в формате ГГГГ-ММ-ДД")
        with container_history_lock:
            try:
                with open(CONTAINER_HISTORY_FILE, encoding="utf-8") as f:
                    records = json.load(f)
            except (OSError, ValueError):
                records = []
        return {"date": day, "records": [x for x in records
                if isinstance(x, dict) and x.get("date") == day]}
    if path == "/api/memory":
        env = read_env(cfg["server_dir"])
        limit = (env.get("SERVER_MEMORY_LIMIT") or "0").strip()
        postgres_limit = (env.get("POSTGRES_MEMORY_LIMIT") or "0").strip()
        usage, percent = "", ""
        try:
            r = dk("stats", "--no-stream", "--format", "{{.MemUsage}}|{{.MemPerc}}", "onec-server")
            if r.returncode == 0 and "|" in r.stdout:
                usage, percent = r.stdout.strip().split("|", 1)
        except Exception:
            pass
        return {"limit": limit, "postgres_limit": postgres_limit,
                "usage": usage, "percent": percent}
    if path == "/api/dist":
        target = q.get("target", [""])[0]
        if target not in ("server", "postgres"):
            raise ValueError("недопустимый каталог")
        d = os.path.join(project("server"), "server" if target == "server" else "postgres", "dist")
        files = []
        if os.path.isdir(d):
            for n in os.listdir(d):
                p = os.path.join(d, n)
                if os.path.isfile(p) and not n.startswith("."):
                    files.append({"name": n, "size": os.path.getsize(p)})
        return {"dir": d, "files": sorted(files, key=lambda x: x["name"])}
    if path == "/api/logs":
        name = q.get("name", [""])[0]
        tail = q.get("tail", ["200"])[0]
        if name not in CONTAINERS or not tail.isdigit():
            raise ValueError("недопустимый запрос")
        r = dk("logs", "--tail", str(min(int(tail), 2000)), name)
        return {"text": (r.stdout + r.stderr)}
    if path in ("/api/infobases", "/api/sessions"):
        key = path.rsplit("/", 1)[1]
        r = dk("exec", "onec-server", "bash", "-c", RAC[key], "_")
        if r.returncode != 0:
            return {"error": (r.stderr or r.stdout).strip() or "rac завершился с ошибкой", "items": []}
        items = parse_rac(r.stdout)
        if key == "infobases":
            # summary list содержит имя и UUID, но не всегда включает параметры СУБД.
            # Запрашиваем полную информацию отдельно для каждой ИБ.
            for item in items:
                details = rac_infobase_details(item.get("infobase", ""), item.get("name", ""))
                item.update({k: v for k, v in details.items() if v})
        return {"items": items}
    if path == "/api/pg":
        r = dk("exec", "onec-postgres", "runuser", "-u", "postgres", "--", "/usr/local/pgbin/psql", "-d", "postgres",
               "-At", "-F", "|", "-c",
               "SELECT datname, pg_size_pretty(pg_database_size(datname)), pg_get_userbyid(datdba) FROM pg_database WHERE NOT datistemplate ORDER BY 1")
        if r.returncode != 0:
            return {"error": (r.stderr or r.stdout).strip(), "items": []}
        items = [dict(zip(("name", "size", "owner"), l.split("|", 2))) for l in r.stdout.splitlines() if l.count("|") >= 2]
        roles_sql = """
            SELECT r.rolname,
                   r.rolsuper::text,
                   r.rolcreatedb::text,
                   r.rolcreaterole::text,
                   r.rolcanlogin::text,
                   r.rolinherit::text,
                   r.rolreplication::text,
                   r.rolbypassrls::text,
                   COALESCE((SELECT string_agg(pg_get_userbyid(m.roleid), ', ' ORDER BY pg_get_userbyid(m.roleid))
                             FROM pg_auth_members m WHERE m.member = r.oid), '')
            FROM pg_roles r
            ORDER BY r.rolname
        """
        rr = dk("exec", "onec-postgres", "runuser", "-u", "postgres", "--",
                "/usr/local/pgbin/psql", "-d", "postgres", "-At", "-F", "|", "-c", roles_sql)
        if rr.returncode != 0:
            return {"items": items, "roles": [], "roles_error": (rr.stderr or rr.stdout).strip()}
        roles = []
        for line in rr.stdout.splitlines():
            cols = line.split("|", 8)
            if len(cols) != 9:
                continue
            roles.append(dict(zip(("name", "superuser", "createdb", "createrole", "login",
                                   "inherit", "replication", "bypassrls", "memberships"), cols)))
        return {"items": items, "roles": roles}
    if path == "/api/files":
        # При открытии раздела «Выгрузки» создаём папки для всех зарегистрированных
        # баз, чтобы структура была видна даже до первой резервной копии.
        if cfg.get("docker"):
            try:
                result = dk("exec", "onec-server", "bash", "-lc", RAC["infobases"])
                if result.returncode == 0:
                    for item in parse_rac(result.stdout):
                        name = item.get("name") or item.get("Name")
                        if name and NAME_RE.fullmatch(name):
                            backup_base_dir(name)
            except Exception as exc:
                print("Не удалось подготовить каталоги резервных копий: %s" % exc, file=sys.stderr)
        return {"backups": list_files("backups"), "export": [], "licenses": list_files("licenses")}
    if path == "/api/job":
        job_id = q.get("id", [""])[0]
        with jobs_lock:
            j = jobs.get(job_id)
        if not j:
            raise ValueError("задача не найдена")
        try:
            since = max(0, int(q.get("since", ["0"])[0] or 0))
        except (TypeError, ValueError):
            raise ValueError("некорректный номер строки журнала")
        return j.snapshot(since)
    return None
