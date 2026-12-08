#!/bin/bash
cd "$(dirname "$0")"

# Используем только настоящий Docker Engine и Docker Compose V2 или новее.
# В первую очередь используем доступ текущего пользователя; sudo — только без запроса пароля.
DOCKER_CMD=(docker)
docker_error=""
if ! docker info >/dev/null 2>&1; then
    if sudo -n docker info >/dev/null 2>&1; then
        DOCKER_CMD=(sudo -n docker)
    else
        docker_error="Docker Engine недоступен или нет прав на подключение к daemon"
    fi
fi

if [[ -z "$docker_error" ]]; then
    SERVER_COMPONENTS=$("${DOCKER_CMD[@]}" version --format '{{json .Server.Components}}' 2>/dev/null || true)
    SERVER_INFO=$("${DOCKER_CMD[@]}" info 2>&1 || true)
    if grep -Eqi 'podman|libpod' <<< "$SERVER_COMPONENTS"$'\n'"$SERVER_INFO"; then
        docker_error="обнаружен Podman/Podman compatibility API. Проект поддерживает только Docker Engine"
    elif [[ -z "$SERVER_COMPONENTS" ]]; then
        docker_error="не удалось определить серверный движок через docker version"
    elif ! grep -Eqi '"Name"[[:space:]]*:[[:space:]]*"Engine"' <<< "$SERVER_COMPONENTS"; then
        docker_error="сервер не идентифицирован как Docker Engine (ожидался компонент Engine)"
    fi
fi

if [[ -z "$docker_error" ]]; then
    COMPOSE_VERSION=$("${DOCKER_CMD[@]}" compose version --short 2>/dev/null || true)
    if [[ "$COMPOSE_VERSION" =~ ^v?([0-9]+)\. ]] && (( BASH_REMATCH[1] >= 2 )); then
        :
    else
        docker_error="требуется Docker Compose V2 или новее; найдено: ${COMPOSE_VERSION:-не установлен}"
    fi
fi

if [[ -n "$docker_error" ]]; then
    echo "ОШИБКА: $docker_error" >&2
    echo "Установите Docker Engine и плагин Docker Compose V2 или новее; Podman не поддерживается." >&2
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

# Создаём каталоги, но не меняем права BACKUP_DIR:
# доступ контейнера к нему должен задаваться владельцем/ACL на хосте.
BACKUP_DIR="${BACKUP_DIR:-./backups}"
mkdir -p licenses "$BACKUP_DIR" || die "не удалось создать каталоги licenses и резервных копий"
chmod 1777 licenses || die "не удалось установить права каталога licenses"
