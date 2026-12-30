#!/usr/bin/env bash
# Import .dt/.cf directly into PostgreSQL using ibcmd; register/update the IB with RAC.
set -Eeuo pipefail
umask 0027
SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
cd "$SCRIPT_DIR"
. "$SCRIPT_DIR/common.sh"
die(){ echo "ОШИБКА: $*" >&2; exit 1; }
[[ $# -ge 3 ]] || die "использование: import.sh <ИБ> <файл> <dt|cf> [пользователь1С] [пароль1С] [пользовательБД] [парольБД] [абсолютный путь]"
IB="$1"; FILE="$2"; KIND="${3,,}"; USER_1C="${4:-}"; PASS_1C="${5:-}"
DB_USER_ARG="${6:-}"; DB_PASS_ARG="${7:-}"; UPLOAD_PATH="${8:-}"; NEW_BASE_ONLY="${9:-}"; DB_NAME_ARG="${10:-}"; LICENSE_FILE="${11:-}"
[[ "$IB" =~ ^[A-Za-z0-9_.-]{1,64}$ && "$IB" != "." && "$IB" != ".." ]] || die "недопустимое имя ИБ"
[[ "$FILE" =~ ^[A-Za-z0-9_.-]{1,180}\.(dt|cf)$ && "${FILE##*.}" == "$KIND" ]] || die "недопустимое имя/расширение файла"
[[ "$KIND" == dt || "$KIND" == cf ]] || die "тип должен быть dt или cf"
if [[ -n "$LICENSE_FILE" ]]; then
  [[ "$NEW_BASE_ONLY" == "new" && "$KIND" == "dt" ]] || die "лицензию можно добавить только при создании новой ИБ из .dt"
  [[ "$LICENSE_FILE" =~ ^[A-Za-z0-9_.-]{1,176}\.lic$ ]] || die "недопустимое имя файла лицензии"
  [[ -s "$SCRIPT_DIR/licenses/$LICENSE_FILE" ]] || die "файл лицензии не найден или пуст: $SCRIPT_DIR/licenses/$LICENSE_FILE"
fi
# Для новой ИБ нельзя подхватывать DB_NAME из .env: там может оставаться имя
# старой базы (например mybase), из-за чего новая ИБ mybase2 подключится к ней.
if [[ "$NEW_BASE_ONLY" == "new" ]]; then
  DB="${DB_NAME_ARG:-$IB}"
else
  DB="${DB_NAME_ARG:-${DB_NAME:-$IB}}"
fi
DB_USER="${DB_USER_ARG:-${DB_USER:-${POSTGRES_USER:-postgres}}}"
DB_PASS="${DB_PASS_ARG:-${DB_PASS:-${POSTGRES_PASSWORD:-}}}"
PG_ADMIN_USER="${POSTGRES_USER:-postgres}"
[[ "$DB" =~ ^[A-Za-z0-9_.-]{1,63}$ && "$DB" != "." && "$DB" != ".." ]] || die "недопустимое имя БД PostgreSQL"
if [[ "$NEW_BASE_ONLY" == "new" ]]; then
  [[ "$DB_USER" =~ ^[A-Za-z0-9_.-]{1,64}$ && -n "$DB_PASS" ]] || die "не заданы корректные реквизиты PostgreSQL для новой базы. Проверьте POSTGRES_USER/POSTGRES_PASSWORD в .env или реквизиты PostgreSQL в настройках базы."
fi
BACKUP_ROOT="$(realpath -m -- "$BACKUP_DIR")"
mkdir -p "$BACKUP_ROOT/$IB"/{dt,cf,pg,logs}
# Если имя PostgreSQL отличается от имени ИБ, готовим и её отдельный каталог.
if [[ "$DB" != "$IB" ]]; then mkdir -p "$BACKUP_ROOT/$DB"/{dt,cf,pg,logs}; fi
if [[ -n "$UPLOAD_PATH" ]]; then HOST_FILE="$UPLOAD_PATH"; else HOST_FILE="$BACKUP_ROOT/$IB/$KIND/$FILE"; [[ -s "$HOST_FILE" ]] || HOST_FILE="$BACKUP_ROOT/$KIND/$FILE"; fi
[[ -s "$HOST_FILE" ]] || die "файл не найден или пуст: $HOST_FILE"
HOST_FILE="$(realpath -- "$HOST_FILE")"
case "$HOST_FILE" in "$BACKUP_ROOT"/*) REL="${HOST_FILE#"$BACKUP_ROOT"/}";; *) die "файл должен находиться внутри BACKUP_DIR=$BACKUP_ROOT";; esac
CONTAINER_FILE="/home/usr1cv8/backups/$REL"
SIZE="$(stat -c %s "$HOST_FILE")"
LOG_DIR="$BACKUP_ROOT/$IB/logs"; mkdir -p "$LOG_DIR"
STAMP="$(date +%Y%m%d_%H%M%S)_$$"; LOG="$LOG_DIR/import_$STAMP.log"
: > "$LOG"; chmod 600 "$LOG"
log(){ echo "[$(date '+%F %T')] $*" | tee -a "$LOG"; }
compose(){ $DOCKER compose "$@"; }
log "Источник: $HOST_FILE ($(numfmt --to=iec "$SIZE")); контейнерный путь: $CONTAINER_FILE"
log "ИБ=$IB; определяю подключение PostgreSQL по данным RAC."
exec 9>"/tmp/1c-import-$IB.lock"
flock -n 9 || die "для ИБ '$IB' уже выполняется импорт"
compose ps --status running --services | grep -qx postgres || die "postgres не запущен"
compose ps --status running --services | grep -qx onec-server || die "onec-server не запущен"

compose exec -T onec-server test -r "$CONTAINER_FILE" || die "onec-server не видит файл. Проверьте mount BACKUP_DIR"
CSIZE="$(compose exec -T onec-server stat -c %s "$CONTAINER_FILE" | tr -d '\r')"
[[ "$CSIZE" == "$SIZE" ]] || die "размер файла в контейнере $CSIZE, ожидался $SIZE"
RAC=/opt/1cv8/current/rac; IBCMD=/opt/1cv8/current/ibcmd
compose exec -T onec-server test -x "$RAC" || die "rac отсутствует в образе"
compose exec -T onec-server test -x "$IBCMD" || die "ibcmd отсутствует в образе; нужна пересборка"
CLUSTER="$(compose exec -T onec-server "$RAC" cluster list | awk '/^cluster[[:space:]]*:/ {print $3; exit}' | tr -d '\r')"
[[ -n "$CLUSTER" ]] || die "RAC не вернул UUID кластера"
find_ib(){ awk -v wanted="$IB" '
function trim(s){sub(/^[ \t]+/,"",s);sub(/[ \t]+$/,"",s);gsub(/^"|"$/,"",s);return s}
 /^infobase[ \t]*:/ {id=$3}
 /^name[ \t]*:/ {n=trim(substr($0,index($0,":")+1));if(n==wanted){print id;exit}}
'; }
SUMMARY="$(compose exec -T onec-server "$RAC" infobase summary list --cluster="$CLUSTER")"
IBID="$(printf '%s\n' "$SUMMARY" | find_ib | tr -d '\r')"
if [[ "$NEW_BASE_ONLY" == "new" ]]; then
  [[ -z "$IBID" ]] || die "информационная база '$IB' уже существует в кластере; выберите другое имя"
  PG_EXISTS="$(compose exec -T postgres runuser -u postgres -- /usr/local/pgbin/psql -U "$PG_ADMIN_USER" -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname='$DB'")"
  [[ -z "$PG_EXISTS" ]] || die "база PostgreSQL '$DB' уже существует; выберите другое имя"
  log "Создаю новую регистрацию 1С и PostgreSQL-базу '$DB' для восстановления архива .dt."
fi
# Для существующей ИБ фактическое подключение к PostgreSQL всегда берём из RAC.
# Значения .env и веб-формы используются только при создании новой ИБ.
if [[ -n "$IBID" && "$NEW_BASE_ONLY" != "new" ]]; then
  IB_INFO="$(compose exec -T onec-server "$RAC" infobase info --cluster="$CLUSTER" --infobase="$IBID" --infobase-user="$USER_1C" --infobase-pwd="$PASS_1C" 2>&1)" || {
    printf '%s\n' "$IB_INFO" | tee -a "$LOG"
    die "не удалось получить параметры подключения ИБ '$IB' через RAC. Укажите пользователя 1С с полными правами администратора ИБ и его пароль."
  }
  RAC_DBMS="$(printf '%s\n' "$IB_INFO" | awk -F: '$1 ~ /^[[:space:]]*dbms[[:space:]]*$/ {sub(/^[[:space:]]*/, "", $2); sub(/[[:space:]]*$/, "", $2); print $2; exit}')"
  RAC_DB="$(printf '%s\n' "$IB_INFO" | awk -F: '$1 ~ /^[[:space:]]*db-name[[:space:]]*$/ {sub(/^[[:space:]]*/, "", $2); sub(/[[:space:]]*$/, "", $2); print $2; exit}')"
  RAC_DB_USER="$(printf '%s\n' "$IB_INFO" | awk -F: '$1 ~ /^[[:space:]]*db-user[[:space:]]*$/ {sub(/^[[:space:]]*/, "", $2); sub(/[[:space:]]*$/, "", $2); print $2; exit}')"
  RAC_DB_SERVER="$(printf '%s\n' "$IB_INFO" | awk -F: '$1 ~ /^[[:space:]]*db-server[[:space:]]*$/ {sub(/^[[:space:]]*/, "", $2); sub(/[[:space:]]*$/, "", $2); print $2; exit}')"
  [[ "$RAC_DBMS" == "PostgreSQL" ]] || die "ИБ '$IB' подключена не к PostgreSQL (СУБД: ${RAC_DBMS:-не определена})"
  [[ "$RAC_DB" =~ ^[A-Za-z0-9_.-]{1,63}$ && "$RAC_DB" != "." && "$RAC_DB" != ".." ]] || die "RAC вернул некорректное имя PostgreSQL-базы: ${RAC_DB:-пусто}"
  [[ "$RAC_DB_USER" =~ ^[A-Za-z0-9_.-]{1,64}$ ]] || die "RAC вернул некорректного пользователя PostgreSQL: ${RAC_DB_USER:-пусто}"
  [[ "$RAC_DB_SERVER" == postgres* ]] || die "ИБ '$IB' подключена к другому серверу PostgreSQL: $RAC_DB_SERVER; автоматическое обновление в этом контейнере отменено"
  DB="$RAC_DB"
  DB_USER="$RAC_DB_USER"
  [[ "$DB_USER" =~ ^[A-Za-z0-9_.-]{1,64}$ ]] || die "RAC вернул некорректного пользователя PostgreSQL: ${DB_USER:-пусто}"
  log "RAC определил подключение: PostgreSQL=$DB; пользователь=$DB_USER; сервер=$RAC_DB_SERVER."
else
  log "Использую параметры PostgreSQL для новой ИБ: база=$DB; пользователь=$DB_USER."
fi
# Если пользователь БД отличается от bootstrap-пользователя из .env,
# создаём/обновляем отдельную роль с LOGIN и CREATEDB. Этого достаточно,
# чтобы RAC мог создать отдельную базу PostgreSQL для новой ИБ.
if [[ "$NEW_BASE_ONLY" == "new" && "$DB_USER" != "$PG_ADMIN_USER" ]]; then
  [[ -n "$DB_PASS" ]] || die "для отдельного пользователя PostgreSQL нужен пароль"
  log "Подготавливаю пользователя PostgreSQL '$DB_USER' с правом CREATEDB."
  compose exec -T postgres runuser -u postgres -- /usr/local/pgbin/psql \
    -U "$PG_ADMIN_USER" -d postgres -v ON_ERROR_STOP=1 \
    -v role="$DB_USER" -v pwd="$DB_PASS" <<'PGSQL'
SELECT format('CREATE ROLE %I WITH LOGIN CREATEDB PASSWORD %L', :'role', :'pwd')
WHERE NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = :'role') \gexec
SELECT format('ALTER ROLE %I WITH LOGIN CREATEDB SUPERUSER PASSWORD %L', :'role', :'pwd') \gexec
PGSQL
  # Временные права нужны только для создания/восстановления новой ИБ.
  # Trap снимает SUPERUSER даже при аварийном завершении import.sh.
  revoke_import_superuser() {
    compose exec -T postgres runuser -u postgres -- /usr/local/pgbin/psql \
      -U "$PG_ADMIN_USER" -d postgres -v ON_ERROR_STOP=1 \
      -v role="$DB_USER" <<'PGSQL' >/dev/null 2>&1 || true
SELECT format('ALTER ROLE %I NOSUPERUSER', :'role') \gexec
PGSQL
  }
  trap revoke_import_superuser EXIT
fi

if [[ "$KIND" == cf ]]; then
  [[ -n "$IBID" ]] || die "информационная база '$IB' не зарегистрирована в кластере"
  log "Обновляю конфигурацию существующей ИБ '$IB' (UUID $IBID); параметры регистрации и контейнер не изменяю."
elif [[ -n "$IBID" && "$NEW_BASE_ONLY" != "new" ]]; then
  log "Использую существующую регистрацию ИБ '$IB' (UUID $IBID) без изменения её параметров подключения."
else
  log "Создаю регистрацию ИБ и PostgreSQL-базу '$DB'."
  compose exec -T onec-server "$RAC" infobase create --cluster="$CLUSTER" --name="$IB" --dbms=PostgreSQL --db-server="postgres port=5432" --db-name="$DB" --db-user="$DB_USER" --db-pwd="$DB_PASS" --locale=ru --create-database 2>&1 | tee -a "$LOG"
  if [[ "$NEW_BASE_ONLY" == "new" ]]; then
    PG_CREATED="$(compose exec -T postgres runuser -u postgres -- /usr/local/pgbin/psql -U "$PG_ADMIN_USER" -d postgres -Atc "SELECT 1 FROM pg_database WHERE datname='$DB'")"
    [[ "$PG_CREATED" == "1" ]] || die "RAC зарегистрировал ИБ, но PostgreSQL-база '$DB' не найдена после команды --create-database"
    log "Проверка PostgreSQL: отдельная база '$DB' действительно создана."
  fi
  SUMMARY="$(compose exec -T onec-server "$RAC" infobase summary list --cluster="$CLUSTER")"
  IBID="$(printf '%s\n' "$SUMMARY" | find_ib | tr -d '\r')"
  [[ -n "$IBID" ]] || die "RAC не вернул UUID созданной ИБ"
fi
[[ -n "$DB_PASS" ]] || die "не задан пароль PostgreSQL для пользователя '$DB_USER'. Пароль нельзя получить из RAC; укажите пароль этой роли в настройках/параметрах импорта."

log "UUID ИБ: $IBID"
# Регистрация новой ИБ через RAC сразу доступна работающему кластеру.
# Для восстановления .dt и создания базы перезапуск onec-server не нужен:
# выполняем ibcmd в текущем контейнере, не прерывая другие информационные базы.
if [[ "$KIND" == dt ]]; then
  log "Восстанавливаю .dt без перезапуска onec-server."
elif [[ "$NEW_BASE_ONLY" == "new" ]]; then
  log "Новая база зарегистрирована; продолжаю без перезапуска onec-server."
else
  log "Перезапуск onec-server не требуется для обновления конфигурации .cf."
fi
AUTH=()
if [[ -n "$USER_1C" ]]; then
  if [[ -n "$PASS_1C" ]]; then
    log "Авторизация 1С: пользователь='$USER_1C'; пароль получен из веб-формы (длина: ${#PASS_1C} символов; значение скрыто)."
  else
    log "ВНИМАНИЕ: для пользователя 1С '$USER_1C' пароль не передан (пустое значение); ibcmd может запросить его интерактивно."
  fi
  AUTH=(--user="$USER_1C" --password="$PASS_1C")
else
  log "Авторизация 1С: пользователь не задан; параметры --user/--password не передаются."
fi
if [[ "$KIND" == dt ]]; then
  log "ВНИМАНИЕ: восстановление .dt полностью заменит содержимое ИБ '$IB'. Запускаю ibcmd restore --force."
  compose exec -T onec-server "$IBCMD" infobase --dbms=PostgreSQL --db-server="postgres port=5432" --db-name="$DB" --db-user="$DB_USER" --db-pwd="$DB_PASS" restore --force "${AUTH[@]}" "$CONTAINER_FILE" 2>&1 | tee -a "$LOG"
else
  log "Загружаю .cf через ibcmd infobase config load."
  compose exec -T onec-server "$IBCMD" infobase --dbms=PostgreSQL --db-server="postgres port=5432" --db-name="$DB" --db-user="$DB_USER" --db-pwd="$DB_PASS" config load "${AUTH[@]}" "$CONTAINER_FILE" 2>&1 | tee -a "$LOG"
  log "Применяю конфигурацию через ibcmd infobase config apply."
  compose exec -T onec-server "$IBCMD" infobase --dbms=PostgreSQL --db-server="postgres port=5432" --db-name="$DB" --db-user="$DB_USER" --db-pwd="$DB_PASS" config apply "${AUTH[@]}" --force 2>&1 | tee -a "$LOG"
fi
log "Операция ibcmd завершилась успешно."
if [[ "$NEW_BASE_ONLY" == "new" && "$DB_USER" != "$PG_ADMIN_USER" ]]; then
  revoke_import_superuser
  trap - EXIT
  log "Временные права SUPERUSER у пользователя PostgreSQL '$DB_USER' отозваны."
fi

# Лицензия активируется только после успешного завершения всех шагов создания
# и восстановления .dt. Активация входит в эту же задачу и не может обогнать импорт.
if [[ -n "$LICENSE_FILE" ]]; then
  log "Восстановление .dt завершено успешно. Активирую лицензию '$LICENSE_FILE'."
  bash "$SCRIPT_DIR/license.sh" activate "$LICENSE_FILE"
  log "Лицензия '$LICENSE_FILE' применена после завершения создания базы."
fi
