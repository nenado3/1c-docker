#!/usr/bin/env bash
# Открывает веб-панель 1С. Если системная служба уже работает — использует её,
# не создавая второй экземпляр. Если служба установлена, но остановлена — запускает её.
set -euo pipefail

PROJECT_DIR="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd -P)"
MANAGER_DIR="$PROJECT_DIR/1c-manager"
SERVICE="${MANAGER_SERVICE:-1c-manager.service}"

command -v python3 >/dev/null 2>&1 || {
  echo "ОШИБКА: нужен python3 (sudo dnf install python3)" >&2
  exit 1
}

# Аргументы командной строки оставляют прежний режим ручного запуска
# (например, ./gui.sh --port 9000).
if (($# > 0)); then
  cd "$PROJECT_DIR"
  exec python3 "$MANAGER_DIR/app.py" "$@"
fi

if command -v systemctl >/dev/null 2>&1 && systemctl cat "$SERVICE" >/dev/null 2>&1; then
  if ! systemctl is-active --quiet "$SERVICE"; then
    echo "Веб-панель остановлена. Запускаю службу $SERVICE..."
    sudo systemctl start "$SERVICE"
  fi

  # Берём адрес панели из строки, следующей непосредственно за сообщением о запуске менеджера.
  # Авторизация теперь выполняется в браузере, токен в URL не передаётся.
  URL=""
  for _ in {1..30}; do
    URL="$(journalctl -u "$SERVICE" -o cat --no-pager 2>/dev/null \
      | grep -A1 'Менеджер 1С запущен на ' \
      | grep -Eo 'https?://[^[:space:]]+' \
      | tail -n 1 \
      | sed 's/[),;.]$//' \
      | sed 's/[?#].*$//' || true)"
    [[ "$URL" == http://* ]] && break
    URL=""
    sleep 1
  done

  if [[ -z "$URL" ]]; then
    echo "ОШИБКА: служба $SERVICE работает, но ссылка панели не найдена в журнале." >&2
    echo "Проверьте: sudo journalctl -u $SERVICE -n 30 --no-pager" >&2
    exit 1
  fi

  if command -v xdg-open >/dev/null 2>&1; then
    xdg-open "$URL" >/dev/null 2>&1 &
  else
    echo "ОШИБКА: не найдена команда xdg-open для открытия браузера." >&2
    exit 1
  fi
  exit 0
fi

# Совместимость с установками без systemd-службы.
cd "$PROJECT_DIR"
exec python3 "$MANAGER_DIR/app.py"
