#!/bin/bash
. "$(dirname "$0")/common.sh"

usage() {
    cat <<USAGE
Использование:
  ./license.sh status     показать файлы лицензий в ./licenses
  ./license.sh add FILE   положить готовый .lic-файл и перезапустить сервер
Получение лицензии выполняется клиентом (папка 1c-client, ./license.sh activate).
USAGE
}

SCRIPT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
LICENSE_DIR="$SCRIPT_DIR/licenses"
mkdir -p "$LICENSE_DIR" && chmod 1777 "$LICENSE_DIR"

case "$1" in
  status) ls -la "$LICENSE_DIR" ;;
  activate)
    [ -n "$2" ] || die "укажите имя файла .lic"
    [[ "$2" =~ ^[A-Za-z0-9_.-]{1,176}\.lic$ ]] || die "недопустимое имя файла лицензии"
    FILE="$LICENSE_DIR/$2"
    [ -s "$FILE" ] || die "файл лицензии не найден или пуст: $FILE"
    echo "Файл лицензии: $FILE"
    echo "Перезапускаю контейнер onec-server, чтобы сервер 1С перечитал лицензию…"
    $DOCKER compose restart onec-server || die "не удалось перезапустить onec-server"
    echo "Перезапуск завершён. Сервер 1С должен перечитать лицензию $2."
    ;;
  add)
    [ -f "$2" ] || die "укажите существующий файл: ./license.sh add файл.lic"
    cp "$2" "$LICENSE_DIR/" && chmod 666 "$LICENSE_DIR/$(basename "$2")"
    $DOCKER compose restart onec-server
    ;;
  *) usage ;;
esac
