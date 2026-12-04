#!/bin/bash
cd "$(dirname "$0")"

# Используем только настоящий Docker Engine и Docker Compose V2.
# Можно явно задать команду через DOCKER=docker или DOCKER="sudo -n docker".
DOCKER="${DOCKER:-docker}"
read -r -a DOCKER_CMD <<< "$DOCKER"
docker_error=""
if ! "${DOCKER_CMD[@]}" info >/dev/null 2>&1; then
    if [[ "$DOCKER" == "docker" ]] && sudo -n docker info >/dev/null 2>&1; then
        DOCKER="sudo -n docker"
        DOCKER_CMD=(sudo -n docker)
    else
        docker_error="Docker Engine недоступен или нет прав на подключение к daemon"
    fi
fi
if [[ -z "$docker_error" ]]; then
    SERVER_COMPONENTS=$("${DOCKER_CMD[@]}" version --format '{{json .Server.Components}}' 2>/dev/null || true)
    SERVER_INFO=$("${DOCKER_CMD[@]}" info 2>&1 || true)
    if grep -Eqi 'podman|libpod' <<< "$SERVER_COMPONENTS"
IB_NAME="${IB_NAME:-mybase}"
DB_NAME="${DB_NAME:-mybase}"
DB_USER="${DB_USER:-${POSTGRES_USER:-postgres}}"
# тот же пароль, что и POSTGRES_PASSWORD в docker-compose.yml/.env
DB_PASS="${DB_PASS:-${POSTGRES_PASSWORD:-}}"
# /opt/1cv8/current создаётся при сборке образа (не зависит от архитектуры)
ONEC_BIN="/opt/1cv8/current"

die() { echo "ОШИБКА: $*" >&2; exit 1; }

# Каталоги, монтируемые в контейнер (создаём заранее, иначе Docker создаст их от root)
BACKUP_DIR="${BACKUP_DIR:-./backups}"
mkdir -p licenses "$BACKUP_DIR" && chmod 1777 licenses && chmod 777 "$BACKUP_DIR" 2>/dev/null || true
\\n'"$SERVER_INFO"; then
        docker_error="обнаружен Podman/Podman compatibility API. Проект поддерживает только Docker Engine"
    elif [[ -z "$SERVER_COMPONENTS" ]]; then
        docker_error="не удалось определить серверный движок через docker version"
    elif ! grep -Eqi '"Name"[[:space:]]*:[[:space:]]*"Engine"' <<< "$SERVER_COMPONENTS"; then
        docker_error="сервер не идентифицирован как Docker Engine (ожидался компонент Engine)"
    fi
fi
if [[ -z "$docker_error" ]]; then
    COMPOSE_VERSION=$("${DOCKER_CMD[@]}" compose version --short 2>/dev/null || true)
    if [[ ! "$COMPOSE_VERSION" =~ ^v?2\\.[0-9]+ ]]; then
        docker_error="требуется Docker Compose V2; найдено: ${COMPOSE_VERSION:-не установлен}"
    fi
fi
if [[ -n "$docker_error" ]]; then
    echo "ОШИБКА: $docker_error" >&2
    echo "Установите Docker Engine и плагин Docker Compose V2; Podman не поддерживается." >&2
    exit 1
fi
DOCKER="${DOCKER_CMD[*]}"

# Версия и пароль БД берутся из .env
set -a; . ./.env; set +a

IB_NAME="${IB_NAME:-mybase}"
DB_NAME="${DB_NAME:-mybase}"
DB_USER="${DB_USER:-${POSTGRES_USER:-postgres}}"
# тот же пароль, что и POSTGRES_PASSWORD в docker-compose.yml/.env
DB_PASS="${DB_PASS:-${POSTGRES_PASSWORD:-}}"
# /opt/1cv8/current создаётся при сборке образа (не зависит от архитектуры)
ONEC_BIN="/opt/1cv8/current"

die() { echo "ОШИБКА: $*" >&2; exit 1; }

# Каталоги, монтируемые в контейнер (создаём заранее, иначе Docker создаст их от root)
BACKUP_DIR="${BACKUP_DIR:-./backups}"
mkdir -p licenses "$BACKUP_DIR" && chmod 1777 licenses && chmod 777 "$BACKUP_DIR" 2>/dev/null || true
