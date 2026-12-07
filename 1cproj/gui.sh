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
    if ! command -v journalctl >/dev/null 2>&1; then
        echo "ОШИБКА: панель уже работает как 1c-manager.service, но journalctl недоступен." >&2
        exit 1
    fi

    URL=$(journalctl -u 1c-manager.service -n 100 --no-pager -o cat 2>/dev/null |
        grep -oE 'http://127\.0\.0\.1:8765/\?token=[A-Za-z0-9_-]+' |
        tail -n 1)

    if [ -z "$URL" ]; then
        echo "ОШИБКА: служба 1c-manager.service работает, но её адрес с токеном не найден в журнале." >&2
        echo "Проверьте: sudo journalctl -u 1c-manager.service -n 50 --no-pager" >&2
        exit 1
    fi

    if ! command -v xdg-open >/dev/null 2>&1; then
        echo "ОШИБКА: не найдена команда xdg-open для открытия браузера." >&2
        exit 1
    fi

    xdg-open "$URL" >/dev/null 2>&1 &
    exit 0
fi

# Если systemd-служба не запущена, сохраняем прежний режим ручного запуска.
exec python3 1c-manager/app.py "$@"
