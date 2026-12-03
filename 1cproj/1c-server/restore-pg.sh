#!/bin/bash
set -Eeuo pipefail
. "$(dirname "$0")/common.sh"

DB="${1:-}"
FILE="${2:-}"
CLEAN="${3:-no}"

[[ "$DB" =~ ^[A-Za-z0-9_.-]{1,63}$ && "$DB" != "." && "$DB" != ".." ]] || die "недопустимое имя целевой базы PostgreSQL"
[[ -f "$FILE" && -s "$FILE" ]] || die "файл .dump не найден или пуст: $FILE"
[[ "$CLEAN" == "yes" || "$CLEAN" == "no" ]] || die "недопустимый режим очистки"

$DOCKER compose ps --status running --services | grep -qx postgres || die "контейнер PostgreSQL не запущен"
pg_psql() {
    $DOCKER compose exec -T postgres runuser -u postgres -- /usr/local/pgbin/psql -d postgres -v ON_ERROR_STOP=1 "$@"
}

echo "Проверяю формат дампа PostgreSQL..."
if ! $DOCKER compose exec -T postgres bash -c 'runuser -u postgres -- /usr/local/pgbin/pg_restore --list' < "$FILE" >/dev/null; then
    die "файл не распознан как архив pg_dump (custom .dump, -Fc)"
fi

ARGS=(--exit-on-error --no-owner --no-privileges)
if [[ "$CLEAN" == "yes" ]]; then
    ARGS+=(--clean --if-exists)
    echo "Включена очистка существующих объектов базы '$DB'."
fi
LOG_DIR="$BACKUP_DIR/$DB/logs"
mkdir -p "$BACKUP_DIR/$DB"/{dt,cf,pg,logs}
LOG="$LOG_DIR/pg_restore_$(date +%Y%m%d_%H%M%S).log"

# При очистке отключаем только выбранную БД. CONNECTION LIMIT 0 запрещает
# новые подключения обычных ролей, а postgres (суперпользователь) может
# подключиться для pg_restore. Исходный лимит обязательно восстанавливается.
LIMIT_CHANGED=no
ORIGINAL_LIMIT=""
restore_connection_limit() {
    if [[ "$LIMIT_CHANGED" == "yes" ]]; then
        echo "Возвращаю исходный лимит подключений базы '$DB' ($ORIGINAL_LIMIT)..." | tee -a "$LOG"
        if ! pg_psql -c "ALTER DATABASE \"$DB\" CONNECTION LIMIT $ORIGINAL_LIMIT;" >> "$LOG" 2>&1; then
            echo "ПРЕДУПРЕЖДЕНИЕ: не удалось вернуть исходный лимит подключений базы '$DB'. Проверьте его вручную." | tee -a "$LOG" >&2
        fi
    fi
}
trap restore_connection_limit EXIT

if [[ "$CLEAN" == "yes" ]]; then
    ORIGINAL_LIMIT="$(pg_psql -Atc "SELECT datconnlimit FROM pg_database WHERE datname = '$DB'")"
    [[ "$ORIGINAL_LIMIT" =~ ^-?[0-9]+$ ]] || die "база PostgreSQL '$DB' не найдена или не удалось прочитать лимит подключений"
    LIMIT_CHANGED=yes
    echo "Временно запрещаю новые подключения к базе '$DB' (остальные базы продолжают работать)..." | tee -a "$LOG"
    pg_psql -c "ALTER DATABASE \"$DB\" CONNECTION LIMIT 0;" >> "$LOG" 2>&1
    echo "Завершаю существующие подключения только к базе '$DB'..." | tee -a "$LOG"
    pg_psql -c "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = '$DB' AND pid <> pg_backend_pid();" >> "$LOG" 2>&1
fi

echo "Восстанавливаю PostgreSQL dump в базу '$DB'..." | tee -a "$LOG"
if $DOCKER compose exec -T postgres bash -c 'DB="$1"; shift; runuser -u postgres -- /usr/local/pgbin/pg_restore "$@" -d "$DB"' _ "$DB" "${ARGS[@]}" < "$FILE" 2>&1 | tee -a "$LOG"; then
    echo "Восстановление PostgreSQL базы '$DB' завершено успешно." | tee -a "$LOG"
else
    die "pg_restore завершился с ошибкой. Журнал: $LOG. База могла быть восстановлена частично."
fi
