#!/bin/bash
. "$(dirname "$0")/common.sh"

mkdir -p licenses && chmod 1777 licenses

[ -n "${POSTGRES_PASSWORD:-}" ] || die "задайте уникальный POSTGRES_PASSWORD в .env до запуска PostgreSQL"

echo "== Запуск postgres и сервера 1С"
$DOCKER compose up -d || die "не удалось запустить контейнеры"

RAC() { $DOCKER compose exec -T onec-server "${ONEC_BIN}/rac" "$@"; }

echo "== Ожидание кластера 1С (до 3 минут)"
CLUSTER_ID=""
for i in $(seq 1 90); do
    CLUSTER_ID=$(RAC cluster list 2>/dev/null | awk '/^cluster/ {print $3; exit}')
    [ -n "$CLUSTER_ID" ] && break
    sleep 2
done

if [ -z "$CLUSTER_ID" ]; then
    echo "Кластер не найден. Вывод rac и логи сервера:"
    RAC cluster list || true
    $DOCKER compose logs --tail=30 onec-server
    die "сервер 1С не отвечает"
fi
echo "Кластер: $CLUSTER_ID"

echo "== Автоматическое создание информационной базы отключено"
echo "Создайте или восстановите информационную базу через веб-менеджер."

echo
echo "Сервер готов. Сеть для клиента: onec-net"
echo "В клиенте: кластер onec-server:1541. Информационную базу выберите после её создания или восстановления."
