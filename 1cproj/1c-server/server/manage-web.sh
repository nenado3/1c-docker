#!/bin/bash
set -Eeuo pipefail
BIN="/opt/1cv8/current"
APACHE_CONF="/etc/apache2/apache2.conf"
WEB_ROOT="/var/www/onec"
ACTION="${1:-status}"
NAME="${2:-}"
fail() { echo "ОШИБКА: $*" >&2; exit 1; }
apache_running() { ps -eo comm=,stat= | awk '$1 == "apache2" || $1 == "httpd" { if ($2 !~ /^Z/) found=1 } END { exit !found }'; }
apache_start() {
  apache2ctl configtest
  if apache_running; then
    echo "Apache уже запущен."
  else
    apache2ctl -k start
  fi
}
apache_reload() {
  apache2ctl configtest
  if apache_running; then
    apache2ctl -k graceful
  else
    apache2ctl -k start
  fi
}
valid_name() { [[ "$1" =~ ^[A-Za-z0-9_.-]{1,63}$ ]]; }
case "$ACTION" in
  start) apache_start ;;
  stop) apache2ctl -k stop ;;
  restart) apache_reload ;;
  status) if apache_running; then echo "Apache запущен."; else echo "Apache остановлен."; fi; apache2ctl -S ;;
  publish|delete)
    valid_name "$NAME" || fail "недопустимое имя базы"
    PUBLICATION_NAME="${3:-$NAME}"
    valid_name "$PUBLICATION_NAME" || fail "недопустимое имя веб-публикации"
    WEBINST=""
    for candidate in "$BIN/webinst" /opt/1cv8/*/webinst; do
      if [[ -x "$candidate" ]]; then WEBINST="$candidate"; break; fi
    done
    [[ -n "$WEBINST" ]] || fail "webinst не найден. Проверьте, что компонент ws установлен в образе 1С."
    if [[ "$ACTION" == "publish" ]]; then
      [[ ! -f "$WEB_ROOT/$PUBLICATION_NAME/default.vrd" ]] || fail "имя веб-публикации уже занято: $PUBLICATION_NAME"
      mkdir -p "$WEB_ROOT/$PUBLICATION_NAME"
      chown -R usr1cv8:grp1cv8 "$WEB_ROOT/$PUBLICATION_NAME"
      echo "Публикация базы '$NAME' под именем '$PUBLICATION_NAME' на Apache 2.4..."
      "$WEBINST" -publish -apache24 -wsdir "$PUBLICATION_NAME" -dir "$WEB_ROOT/$PUBLICATION_NAME" -connstr "Srvr=localhost;Ref=$NAME;" -confpath "$APACHE_CONF"
      chown -R usr1cv8:grp1cv8 "$WEB_ROOT/$PUBLICATION_NAME"
      apache2ctl configtest
      apache_reload
      echo "Веб-клиент опубликован: http://<IP-сервера>/$PUBLICATION_NAME"
    else
      echo "Удаление публикации '$PUBLICATION_NAME' базы '$NAME'..."
      # В некоторых случаях каталог публикации остаётся, а webinst уже не находит
      # запись в Apache-конфигурации (например, после ручного изменения конфигурации).
      # В таком случае удаляем только каталог именно этой публикации и не прерываем снятие.
      DELETE_OUTPUT=""
      if ! DELETE_OUTPUT=$("$WEBINST" -delete -apache24 -wsdir "$PUBLICATION_NAME" -confpath "$APACHE_CONF" 2>&1); then
        if grep -Fqi "Публикация не найдена" <<<"$DELETE_OUTPUT"; then
          if [[ -d "$WEB_ROOT/$PUBLICATION_NAME" ]]; then
            echo "Запись публикации в Apache не найдена; удаляю оставшийся каталог '$PUBLICATION_NAME'."
          else
            echo "Запись и каталог публикации '$PUBLICATION_NAME' уже отсутствуют."
          fi
        else
          echo "$DELETE_OUTPUT" >&2
          fail "не удалось снять веб-публикацию '$PUBLICATION_NAME'"
        fi
      fi
      [[ -n "$DELETE_OUTPUT" ]] && echo "$DELETE_OUTPUT"
      if [[ -d "$WEB_ROOT/$PUBLICATION_NAME" ]]; then
        rm -rf -- "$WEB_ROOT/$PUBLICATION_NAME"
      fi
      apache2ctl configtest
      apache_reload
      echo "Публикация '$PUBLICATION_NAME' удалена."
    fi
    ;;
  *) fail "использование: manage-web.sh {start|stop|restart|status|publish|delete} [имя-базы]" ;;
esac
