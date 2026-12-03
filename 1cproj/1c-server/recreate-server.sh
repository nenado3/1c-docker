#!/bin/bash
set -euo pipefail
. "$(dirname "$0")/common.sh"

echo "== Сборка только образа onec-server (PostgreSQL не пересобирается)"
$DOCKER compose build --progress=plain onec-server

echo "== Пересоздание только контейнера onec-server"
$DOCKER compose up -d --force-recreate onec-server

echo "== Проверка состояния"
$DOCKER compose ps onec-server postgres
echo "Готово. Контейнер и данные PostgreSQL не пересоздавались."
