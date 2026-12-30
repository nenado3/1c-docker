"""Сценарии выполнения команд и фоновых действий менеджера."""
from manager.core import *

def do_action(body):
    a = body.get("action")
    if a == "container_op":
        name, op = need(body, "name"), need(body, "op")
        if name not in CONTAINERS or op not in ("start", "stop", "restart"):
            raise ValueError("недопустимое действие")
        return run_job("%s %s" % (op, name), cfg["docker"] + [op, name])
    if a == "compose_op":
        proj, op = need(body, "project"), need(body, "op")
        if proj != "server" or op not in ("up", "stop", "restart"):
            raise ValueError("недопустимое действие")
        d = project(proj)
        if op == "up":
            return script_job("Запуск сервера (postgres + 1С)", "server", "start.sh")
        return run_job("Сервер: %s" % op, cfg["docker"] + ["compose", op], cwd=d)
    if a == "build":
        proj = need(body, "project")
        if proj != "server":
            raise ValueError("недопустимый проект")
        args = []
        if proj == "server":
            # необязательные папки с установщиками: пустая строка — использовать server/dist и postgres/dist
            for key, label in (("server_dist", "установщики 1С"), ("pg_dist", "пакеты PostgreSQL")):
                v = str(body.get(key, "")).strip()
                if v:
                    if len(v) > 400 or not os.path.isabs(v) or not os.path.isdir(v):
                        raise ValueError("папка для %s не найдена: %s" % (label, v))
                args.append(v)
            # Версия платформы задаётся в диалоге сборки и сохраняется в .env.
            version = str(body.get("onec_version") or read_env(project("server")).get("ONEC_VERSION") or "").strip()
            if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+", version):
                raise ValueError("версия 1С должна быть в формате 8.5.1.1522")
            write_env_value(os.path.join(project("server"), ".env"), "ONEC_VERSION", version)
            # Лимиты контейнеров сохраняются в .env и применяются при запуске/пересоздании.
            limits = (
                ("memory", "SERVER_MEMORY_LIMIT", project("server")),
                ("postgres_memory", "POSTGRES_MEMORY_LIMIT", project("server")),
            )
            for field, env_key, directory in limits:
                value = str(body.get(field, "")).strip().lower()
                if value:
                    if not MEM_RE.match(value):
                        raise ValueError("%s: укажите 0 или значение, например 8g, 512m" % env_key)
                    write_env_value(os.path.join(directory, ".env"), env_key, value)
        return script_job("Сборка образов (%s)" % proj, proj, "build.sh", *args)
    if a == "update_image":
        proj = need(body, "project")
        if proj != "server":
            raise ValueError("доступна только серверная часть")
        version = need(body, "onec_version", re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$"), 32)
        write_env_value(os.path.join(project("server"), ".env"), "ONEC_VERSION", version)
        return script_job("Обновление Docker-образов (1С %s + PostgreSQL)" % version,
                          proj, "update-image.sh")
    if a == "recreate_server":
        d = project("server")
        version = need(body, "onec_version", re.compile(r"^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$"), 32)
        write_env_value(os.path.join(d, ".env"), "ONEC_VERSION", version)
        return script_job("Сборка образа 1С %s и пересоздание onec-server" % version,
                          "server", "recreate-server.sh")
    if a == "set_memory":
        val = need(body, "limit").lower()
        if not MEM_RE.match(val):
            raise ValueError("лимит памяти: 0 (без лимита) или число с суффиксом, например 8g, 512m")
        d = project("server")
        write_env_value(os.path.join(d, ".env"), "SERVER_MEMORY_LIMIT", val)
        title = "Память сервера 1С: без лимита" if val == "0" else "Память сервера 1С: %s" % val
        return run_job(title, cfg["docker"] + ["compose", "up", "-d", "onec-server"], cwd=d)
    if a == "start_containers":
        d = project("server")
        if not cfg["docker"]:
            raise ValueError("Docker недоступен для этого пользователя")
        if not os.path.isfile(os.path.join(d, ".env")):
            raise ValueError("Сначала настройте файл .env сервера")
        if not read_env(d).get("POSTGRES_PASSWORD"):
            raise ValueError("Задайте уникальный POSTGRES_PASSWORD в .env до создания контейнеров")
        return run_job("Создание контейнеров PostgreSQL и сервера 1С",
                       cfg["docker"] + ["compose", "up", "-d", "postgres", "onec-server"], cwd=d)
    if a == "start_server":
        return script_job("Запуск сервера и создание базы", "server", "start.sh")
    if a == "start_server_with_dt":
        ib = need(body, "ib", NAME_RE)
        filename = need(body, "filename", re.compile(r"^[A-Za-z0-9_.-]{1,180}\.dt$", re.I), 190)
        db_name = str(body.get("db_name") or ib).strip()
        db_user = str(body.get("db_user") or "").strip()
        db_pwd = str(body.get("db_pwd") or "")
        if not re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", db_name):
            raise ValueError("имя базы PostgreSQL должно содержать 1–63 допустимых символа")
        if db_user and not NAME_RE.match(db_user):
            raise ValueError("недопустимое имя пользователя PostgreSQL")
        if bool(db_user) != bool(db_pwd):
            raise ValueError("для отдельного пользователя PostgreSQL укажите и логин, и пароль; иначе оставьте оба поля пустыми для использования .env")
        if len(db_pwd) > 200:
            raise ValueError("слишком длинный пароль PostgreSQL")
        uploaded_file = os.path.join(backup_base_dir(ib, "dt"), filename)
        if not os.path.isfile(uploaded_file) or os.path.getsize(uploaded_file) <= 0:
            raise ValueError("Загруженный .dt не найден или пуст: %s" % uploaded_file)
        license_filename = str(body.get("license_filename") or "").strip()
        if license_filename:
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,176}\.lic", license_filename, re.I):
                raise ValueError("недопустимое имя файла лицензии")
            license_path = os.path.join(data_dir("licenses"), license_filename)
            if not os.path.isfile(license_path) or os.path.getsize(license_path) <= 0:
                raise ValueError("файл лицензии не найден или пуст: %s" % license_path)
        return script_job("Запуск сервера и создание базы %s из .dt" % ib, "server",
                          "start-with-dt.sh", ib, filename, uploaded_file, db_name, db_user, db_pwd,
                          license_filename)
    if a == "backup_dt":
        ib = need(body, "ib", NAME_RE)
        # Защита на стороне сервера: выгрузка запрещена, пока в базе есть сеансы.
        # При ошибке проверки также запрещаем операцию (fail closed).
        if not cfg["docker"]:
            raise ValueError("Docker недоступен: невозможно проверить активные сеансы")
        sessions_result = dk("exec", "onec-server", "bash", "-c", RAC["sessions"], timeout=30)
        if sessions_result.returncode != 0:
            raise ValueError("Не удалось проверить активные сеансы: %s" %
                             (sessions_result.stderr.strip() or sessions_result.stdout.strip()))
        bases_result = dk("exec", "onec-server", "bash", "-c", RAC["infobases"], timeout=30)
        if bases_result.returncode != 0:
            raise ValueError("Не удалось определить информационную базу: %s" %
                             (bases_result.stderr.strip() or bases_result.stdout.strip()))
        base_ids = [x.get("infobase") for x in parse_rac(bases_result.stdout)
                    if x.get("name") == ib and x.get("infobase")]
        if not base_ids:
            raise ValueError("Информационная база «%s» не найдена в кластере" % ib)
        active = [x for x in parse_rac(sessions_result.stdout)
                  if x.get("infobase") in base_ids]
        if active:
            raise ValueError("В базе «%s» активны пользователи (%d сеанс(ов)). Завершите их и обновите список." %
                             (ib, len(active)))
        user, pwd = effective_base_credentials(ib, body.get("user", ""), body.get("pwd", ""))
        args = [ib] + ([user, pwd] if user else [])
        return script_job("Выгрузка .dt базы %s" % ib, "server", "backup.sh", *args)
    if a == "backup_cf":
        ib = need(body, "ib", NAME_RE)
        user, pwd = effective_base_credentials(ib, body.get("user", ""), body.get("pwd", ""))
        args = ["--cf", ib] + ([user, pwd] if user else [])
        return script_job("Выгрузка .cf конфигурации базы %s" % ib, "server", "backup.sh", *args)
    if a == "import_file":
        ib = need(body, "ib", NAME_RE)
        filename = need(body, "filename", re.compile(r"^[A-Za-z0-9_.-]{1,180}\.(dt|cf)$", re.I), 190)
        kind = filename.rsplit(".", 1)[1].lower()
        new_base = bool(body.get("new_base"))
        license_filename = str(body.get("license_filename") or "").strip()
        if license_filename:
            if not new_base or kind != "dt":
                raise ValueError("автоматическое добавление лицензии доступно только при создании новой ИБ из .dt")
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,176}\.lic", license_filename, re.I):
                raise ValueError("недопустимое имя файла лицензии")
            license_path = os.path.join(data_dir("licenses"), license_filename)
            if not os.path.isfile(license_path) or os.path.getsize(license_path) <= 0:
                raise ValueError("файл лицензии не найден или пуст: %s" % license_path)
        # Новая ИБ создаётся без пользователей 1С: авторизация 1С при создании не нужна.
        user, pwd = ("", "") if new_base else effective_base_credentials(ib, body.get("user", ""), body.get("pwd", ""))
        # реквизиты PostgreSQL можно задать в панели; пустые — берутся из .env
        db_name = str(body.get("db_name") or ib).strip()
        if new_base and not re.fullmatch(r"[A-Za-z0-9_.-]{1,63}", db_name):
            raise ValueError("имя базы PostgreSQL должно содержать 1–63 допустимых символа")
        saved_credentials = get_base_credentials(ib)
        db_user = str(body.get("db_user") or saved_credentials.get("db_username") or "").strip()
        db_pwd = str(body.get("db_pwd") or saved_credentials.get("db_password") or "")
        if db_user and not NAME_RE.match(db_user):
            raise ValueError("недопустимое имя пользователя PostgreSQL")
        if new_base and bool(db_user) != bool(db_pwd):
            raise ValueError("для отдельного пользователя PostgreSQL укажите и логин, и пароль; иначе оставьте оба поля пустыми для использования .env")
        if len(db_pwd) > 200:
            raise ValueError("слишком длинный пароль PostgreSQL")
        # Передаём import.sh тот же абсолютный путь, куда API загрузки реально сохранил файл.
        # Это исключает расхождение BACKUP_DIR/cwd между веб-панелью и shell-скриптом.
        uploaded_file = os.path.join(backup_base_dir(ib, kind), filename)
        if not os.path.isfile(uploaded_file):
            raise ValueError("Загрузка не найдена на диске: %s. Проверьте ответ загрузки и каталог BACKUP_DIR." % uploaded_file)
        if os.path.getsize(uploaded_file) <= 0:
            raise ValueError("Загруженный файл пустой: %s" % uploaded_file)
        if new_base and kind != "dt":
            raise ValueError("создание новой базы поддерживается только из файла .dt")
        if kind == "cf":
            # Защита на стороне сервера: не начинаем обновление конфигурации,
            # пока в выбранной информационной базе остаются пользовательские сеансы.
            clusters = parse_rac(rac_call("cluster", "list"))
            cluster = next((item.get("cluster") for item in clusters if item.get("cluster")), None)
            if not cluster:
                raise ValueError("кластер 1С не найден")
            bases = parse_rac(rac_call("infobase", "summary", "list", "--cluster=" + cluster))
            base_info = next((item for item in bases if (item.get("name") or item.get("Name")) == ib), None)
            base_id = (base_info or {}).get("infobase")
            if not base_id:
                raise ValueError("не удалось определить идентификатор выбранной информационной базы")
            sessions = parse_rac(rac_call("session", "list", "--cluster=" + cluster))
            active = [item for item in sessions if item.get("infobase") == base_id]
            if active:
                raise ValueError("обновление заблокировано: в базе %s остаётся активных сеансов: %d" % (ib, len(active)))
        # Девятый аргумент включает строгий режим: только новая ИБ и новая БД PostgreSQL.
        args = [ib, filename, kind, user, pwd, db_user, db_pwd, uploaded_file,
                "new" if new_base else "", db_name if new_base else "", license_filename]
        title = "Создание базы %s из .dt" % ib if new_base else "Импорт .%s в базу %s" % (kind, ib)
        return script_job(title, "server", "import.sh", *args)
    if a == "backup_pg":
        return script_job("Дамп PostgreSQL %s" % need(body, "db", NAME_RE), "server", "backup.sh", "--pg", need(body, "db", NAME_RE))
    if a == "postgres_create_admin":
        username = need(body, "username", NAME_RE)
        password = body.get("password", "")
        if not isinstance(password, str) or len(password) < 12 or len(password) > 128 or "\x00" in password:
            raise ValueError("пароль должен содержать от 12 до 128 символов")
        # Имена ролей проверяются регулярным выражением и заключаются в кавычки;
        # пароль экранируется как SQL-литерал, чтобы исключить инъекцию.
        role_ident = '"' + username.replace('"', '""') + '"'
        password_literal = "'" + password.replace("'", "''") + "'"
        sql = "CREATE ROLE " + role_ident + " WITH LOGIN SUPERUSER PASSWORD " + password_literal
        return run_job("Создание администратора PostgreSQL %s" % username,
                       cfg["docker"] + ["exec", "onec-postgres", "runuser", "-u", "postgres", "--",
                                        "/usr/local/pgbin/psql", "-d", "postgres", "-v", "ON_ERROR_STOP=1",
                                        "-c", sql])
    if a == "postgres_update_role":
        username = need(body, "username", NAME_RE)
        if username == "postgres" or username.startswith("pg_"):
            raise ValueError("системные роли PostgreSQL изменять через веб-панель нельзя")
        flags = ("login", "superuser", "createdb", "createrole", "inherit", "replication", "bypassrls")
        values = {}
        for flag in flags:
            value = body.get(flag)
            if not isinstance(value, bool):
                raise ValueError("некорректное значение права: %s" % flag)
            values[flag] = value
        role_ident = '"' + username.replace('"', '""') + '"'
        clauses = []
        for flag, sql_name in (("login", "LOGIN"), ("superuser", "SUPERUSER"),
                               ("createdb", "CREATEDB"), ("createrole", "CREATEROLE"),
                               ("inherit", "INHERIT"), ("replication", "REPLICATION"),
                               ("bypassrls", "BYPASSRLS")):
            clauses.append((" " if values[flag] else " NO") + sql_name)
        sql = "ALTER ROLE " + role_ident + " WITH" + "".join(clauses)
        return run_job("Изменение прав PostgreSQL: %s" % username,
                       cfg["docker"] + ["exec", "onec-postgres", "runuser", "-u", "postgres", "--",
                                        "/usr/local/pgbin/psql", "-d", "postgres", "-v", "ON_ERROR_STOP=1",
                                        "-c", sql])
    if a == "postgres_drop_role":
        username = need(body, "username", NAME_RE)
        if username == "postgres" or username.startswith("pg_"):
            raise ValueError("системные роли PostgreSQL удалять через веб-панель нельзя")
        role_ident = '"' + username.replace('"', '""') + '"'
        # Без CASCADE: PostgreSQL сам откажет, если у роли остались зависимости.
        sql = "DROP ROLE " + role_ident
        return run_job("Удаление пользователя PostgreSQL %s" % username,
                       cfg["docker"] + ["exec", "onec-postgres", "runuser", "-u", "postgres", "--",
                                        "/usr/local/pgbin/psql", "-d", "postgres", "-v", "ON_ERROR_STOP=1",
                                        "-c", sql])
    if a == "postgres_drop_db":
        db = need(body, "db", NAME_RE)
        if db.lower() in ("postgres", "template0", "template1"):
            raise ValueError("системные базы PostgreSQL удалять нельзя")
        # Сначала завершаем подключения, затем отдельной командой выполняем DROP DATABASE
        # (эта команда не может выполняться внутри транзакции).
        identifier = '"' + db.replace('"', '""') + '"'
        terminate_sql = "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '%s' AND pid <> pg_backend_pid();" % db.replace("'", "''")
        return run_job("Удаление базы PostgreSQL %s" % db,
                       cfg["docker"] + ["exec", "onec-postgres", "runuser", "-u", "postgres", "--",
                                        "/usr/local/pgbin/psql", "-d", "postgres", "-v", "ON_ERROR_STOP=1",
                                        "-c", terminate_sql, "-c", "DROP DATABASE " + identifier])
    if a == "restore_pg_dump":
        db = need(body, "db", NAME_RE)
        filename = need(body, "filename", re.compile(r"^[A-Za-z0-9_.-]{1,180}\.dump$", re.I), 190)
        uploaded_file = os.path.join(backup_base_dir(db, "pg"), filename)
        if not os.path.isfile(uploaded_file) or os.path.getsize(uploaded_file) <= 0:
            raise ValueError("Загруженный .dump не найден или пуст")
        clean = "yes" if body.get("clean") else "no"
        title = "Восстановление PostgreSQL dump в %s%s" % (db, " с очисткой объектов" if clean == "yes" else "")
        return script_job(title, "server", "restore-pg.sh", db, uploaded_file, clean)
    if a == "apache_op":
        op = need(body, "op")
        if op not in ("start", "stop", "restart", "status"):
            raise ValueError("недопустимое действие Apache")
        return run_job("Apache: " + op, cfg["docker"] + ["exec", "onec-server", "/usr/local/bin/manage-web.sh", op])
    if a in ("web_publish", "web_delete"):
        name = need(body, "name", NAME_RE)
        # Имя публикации берём из серверного хранилища, а не доверяем
        # значению из HTML: так устаревшая вкладка не опубликует базу под её
        # исходным именем после сохранения пользовательского адреса.
        saved_names = load_base_publication_names()
        publication_name = str(saved_names.get(name) or name).strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,62}", publication_name):
            raise ValueError("сохранено некорректное имя веб-публикации для базы %s" % name)
        op = "publish" if a == "web_publish" else "delete"
        title = ("Публикация веб-клиента базы " if op == "publish" else "Удаление веб-публикации базы ") + name
        return run_job(title, cfg["docker"] + ["exec", "onec-server", "/usr/local/bin/manage-web.sh", op, name, publication_name])
    if a == "license_distribution_allow":
        ids = body.get("infobases")
        if not isinstance(ids, list) or not ids or len(ids) > 100:
            raise ValueError("выберите хотя бы одну информационную базу")
        if any(not isinstance(i, str) or not UUID_RE.fullmatch(i) for i in ids):
            raise ValueError("получен некорректный идентификатор информационной базы")
        # Для каждой ИБ используем её собственные сохранённые реквизиты;
        # введённые вручную значения остаются общим переопределением.
        manual_user, manual_password = str(body.get("ib_user", "")).strip(), str(body.get("ib_pwd", ""))
        commands = ["set -e", "R=/opt/1cv8/current/rac",
                    'C=$("$R" cluster list 2>&1 | awk \'/^cluster/{print $3; exit}\')',
                    '[ -n "$C" ] || { echo "Кластер 1С не найден" >&2; exit 3; }']
        for infobase_id in ids:
            (ib_user, ib_pwd), _base_name = effective_credentials_for_id(
                infobase_id, manual_user, manual_password)
            if not ib_user:
                raise ValueError("для одной из выбранных баз не заданы учётные данные 1С")
            commands.append('"$R" infobase update --cluster="$C" --infobase="%s" --infobase-user=%s --infobase-pwd=%s --license-distribution=allow' %
                            (infobase_id, shlex.quote(ib_user), shlex.quote(ib_pwd)))
        script = "\n".join(commands)
        return run_job("Разрешение выдачи лицензий для %d баз" % len(ids),
                       cfg["docker"] + ["exec", "onec-server", "bash", "-lc", script])
    if a == "license_server_activate":
        filename = need(body, "filename", re.compile(r"^[A-Za-z0-9_.-]{1,176}\.lic$", re.I), 180)
        license_file = os.path.join(data_dir("licenses"), filename)
        if not os.path.isfile(license_file) or os.path.getsize(license_file) <= 0:
            raise ValueError("Файл лицензии не найден или пуст: %s" % license_file)
        return script_job("Активация лицензии на сервере: %s" % filename, "server", "license.sh", "activate", filename)
    if a == "infobase_create":
        n = need(body, "name", NAME_RE)
        db = str(body.get("db_name") or n).strip()
        if not NAME_RE.match(db):
            raise ValueError("недопустимое имя базы PostgreSQL")
        # Подготавливаем каталоги базы заранее; выгрузки и журналы будут попадать сюда.
        for kind in ("dt", "cf", "logs"):
            backup_base_dir(n, kind)
        backup_base_dir(db, "pg")
        return rac_job("Создание базы %s" % n, "create", n, db, need(body, "db_user", NAME_RE), need(body, "db_pwd"))
    if a == "infobase_drop":
        i = need(body, "id", UUID_RE)
        (ib_user, ib_pwd), _base_name = effective_credentials_for_id(i, body.get("ib_user", ""), body.get("ib_pwd", ""))
        if not ib_user:
            raise ValueError("для этой базы не заданы учётные данные 1С")
        return rac_job("Удаление базы %s" % i, "drop", i, ib_user, ib_pwd,
                       "--drop-database" if body.get("drop_db") else "")
    if a == "infobase_sessions_allow_user":
        i = need(body, "id", UUID_RE)
        (ib_user, ib_pwd), _base_name = effective_credentials_for_id(i, body.get("ib_user", ""), body.get("ib_pwd", ""))
        if not ib_user:
            raise ValueError("для этой базы не заданы учётные данные 1С")
        permission_code = need(body, "permission_code", re.compile(r"^[A-Za-z0-9_-]{8,64}$"), 64)
        commands = ["set -e", "R=/opt/1cv8/current/rac",
                    'C=$("$R" cluster list 2>&1 | awk \'/^cluster/{print $3; exit}\')',
                    '[ -n "$C" ] || { echo "Кластер 1С не найден" >&2; exit 3; }',
                    '"$R" infobase update --cluster="$C" --infobase=%s --infobase-user=%s --infobase-pwd=%s --sessions-deny=on --scheduled-jobs-deny=on --denied-message=%s --permission-code=%s' %
                    (shlex.quote(i), shlex.quote(ib_user), shlex.quote(ib_pwd),
                     shlex.quote("База закрыта. Для разрешённого входа используйте код доступа."),
                     shlex.quote(permission_code))]
        return run_job("Настройка разрешённого входа в заблокированную базу",
                       cfg["docker"] + ["exec", "onec-server", "bash", "-lc", "; ".join(commands)])
    if a == "infobase_sessions_lock":
        i = need(body, "id", UUID_RE)
        (ib_user, ib_pwd), _base_name = effective_credentials_for_id(i, body.get("ib_user", ""), body.get("ib_pwd", ""))
        if not ib_user:
            raise ValueError("для этой базы не заданы учётные данные 1С")
        locked = body.get("locked")
        if not isinstance(locked, bool):
            raise ValueError("не задано состояние блокировки")
        state = "on" if locked else "off"
        message = "База заблокирована через веб-панель" if locked else ""
        commands = ["set -e", "R=/opt/1cv8/current/rac",
                    'C=$("$R" cluster list 2>&1 | awk \'/^cluster/{print $3; exit}\')',
                    '[ -n "$C" ] || { echo "Кластер 1С не найден" >&2; exit 3; }',
                    '"$R" infobase update --cluster="$C" --infobase=%s --infobase-user=%s --infobase-pwd=%s --sessions-deny=%s --scheduled-jobs-deny=%s%s' %
                    (shlex.quote(i), shlex.quote(ib_user), shlex.quote(ib_pwd), state, state,
                     ' --denied-message=' + shlex.quote(message) if locked else '')]
        return run_job(("Блокировка" if locked else "Разблокировка") + " информационной базы",
                       cfg["docker"] + ["exec", "onec-server", "bash", "-lc", "; ".join(commands)])
    if a == "session_kill":
        return rac_job("Завершение сеанса", "kill", need(body, "id", UUID_RE))
    if a == "session_kill_many":
        ids = body.get("ids")
        if not isinstance(ids, list) or not ids or len(ids) > 500:
            raise ValueError("список сеансов пуст или слишком велик")
        valid_ids = []
        for value in ids:
            sid = str(value).strip()
            if not UUID_RE.fullmatch(sid):
                raise ValueError("получен некорректный идентификатор сеанса")
            if sid not in valid_ids:
                valid_ids.append(sid)
        return rac_job("Завершение сеансов: %d" % len(valid_ids), "kill_many", *valid_ids)
    raise ValueError("неизвестное действие")
