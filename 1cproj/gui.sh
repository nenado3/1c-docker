#!/bin/bash
# Запуск графической панели управления контейнерами 1С.
# Если панель уже запущена системной службой, открываем её в браузере,
# не создавая второй экземпляр приложения на занятом порту.
cd "$(dirname "$0")" || exit 1

command -v python3 >/dev/null 2>&1 || {
    echo "ОШИБКА: нужен python3 (sudo dnf install python3)" >&2
    exit 1
}

if command -v systemctl >/dev/null 2>&1 &&
   systemctl is-active --quiet 1c-manager.service; then
    TOKEN_FILE="${ONEC_MANAGER_TOKEN_FILE:-$HOME/.config/1c-manager/token}"
    if [ ! -r "$TOKEN_FILE" ]; then
        echo "ОШИБКА: файл токена не найден или недоступен: $TOKEN_FILE" >&2
        exit 1
    fi

    TOKEN=$(cat "$TOKEN_FILE")
    if [ -z "$TOKEN" ]; then
        echo "ОШИБКА: файл токена пуст." >&2
        exit 1
    fi

    if ! command -v xdg-open >/dev/null 2>&1; then
        echo "ОШИБКА: не найдена команда xdg-open для открытия браузера." >&2
        exit 1
    fi

    xdg-open "http://127.0.0.1:8765/?token=${TOKEN}" >/dev/null 2>&1 &
    exit 0
fi

# Если systemd-служба не запущена, сохраняем прежний режим ручного запуска.
exec python3 1c-manager/app.py "$@"
