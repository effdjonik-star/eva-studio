#!/usr/bin/env bash
# Свой VPN-сервер (Xray, VLESS + Reality) на чистом VPS с Ubuntu или Debian.
#
# Установка:      curl -fsSL https://raw.githubusercontent.com/effdjonik-star/eva-studio/main/vpn/install.sh | sudo bash
# Ссылка ещё раз: curl -fsSL https://raw.githubusercontent.com/effdjonik-star/eva-studio/main/vpn/install.sh | sudo bash -s show
#
# Повторный запуск безопасен: ключи сохраняются, ссылка для телефона не меняется.
# Настройки (необязательно): SNI=сайт-маскировка (по умолчанию dl.google.com), PORT=443.

set -euo pipefail

SNI="${SNI:-dl.google.com}"
PORT="${PORT:-443}"
STATE_DIR="${STATE_DIR:-/usr/local/etc/xray}"
STATE="$STATE_DIR/vpn-client.env"
CONFIG="$STATE_DIR/config.json"
XRAY_BIN="${XRAY_BIN:-/usr/local/bin/xray}"
TEST_MODE="${TEST_MODE:-0}"   # 1 = только собрать конфиг (для проверки скрипта), без apt/systemd

say()  { printf '\n\033[1;36m== %s\033[0m\n' "$*"; }
die()  { printf '\n\033[1;31mОшибка: %s\033[0m\n' "$*" >&2; exit 1; }

need_root() {
  [ "$TEST_MODE" = 1 ] && return
  [ "$(id -u)" -eq 0 ] || die "запустите через sudo (или под root)."
  command -v apt-get >/dev/null || die "нужен Ubuntu или Debian (не найден apt-get)."
}

install_packages() {
  [ "$TEST_MODE" = 1 ] && return
  say "Устанавливаю пакеты"
  export DEBIAN_FRONTEND=noninteractive
  # </dev/null: при запуске через «curl | bash» программы не должны читать stdin
  apt-get update -qq </dev/null || die "apt-get update не сработал."
  apt-get install -y -qq curl ca-certificates openssl qrencode </dev/null >/dev/null || die "не удалось установить пакеты."
}

install_xray() {
  [ "$TEST_MODE" = 1 ] && return
  if [ -x "$XRAY_BIN" ]; then
    say "Xray уже установлен: $("$XRAY_BIN" version | head -1)"
    return
  fi
  say "Устанавливаю Xray (официальный установщик XTLS/Xray-install)"
  local inst
  inst="$(mktemp)"
  curl -fsSL -o "$inst" https://raw.githubusercontent.com/XTLS/Xray-install/main/install-release.sh \
    || die "не удалось скачать установщик Xray (проверьте интернет на сервере)."
  bash "$inst" install </dev/null || die "установщик Xray завершился с ошибкой (см. сообщения выше)."
  rm -f "$inst"
  [ -x "$XRAY_BIN" ] || die "Xray не установился: нет файла $XRAY_BIN."
}

make_keys() {
  if [ -f "$STATE" ]; then
    say "Беру сохранённые ключи из $STATE"
    # shellcheck disable=SC1090
    . "$STATE"
    return
  fi
  say "Создаю ключи"
  UUID="$("$XRAY_BIN" uuid)"
  local out
  out="$("$XRAY_BIN" x25519)"
  # Старые версии Xray: "Private key:/Public key:", новые: "PrivateKey:/Password (PublicKey):"
  PRIVATE_KEY="$(printf '%s\n' "$out" | awk -F': *' 'tolower($1) ~ /^private ?key$/ {print $2; exit}')"
  PUBLIC_KEY="$(printf '%s\n' "$out" | awk -F': *' 'tolower($1) ~ /^(public ?key|password)/ {print $2; exit}')"
  [ -n "$PRIVATE_KEY" ] && [ -n "$PUBLIC_KEY" ] || die "не удалось прочитать ключи из 'xray x25519': $out"
  SHORT_ID="$(openssl rand -hex 8)"
  mkdir -p "$STATE_DIR"
  umask 077
  cat >"$STATE" <<EOF
UUID='$UUID'
PRIVATE_KEY='$PRIVATE_KEY'
PUBLIC_KEY='$PUBLIC_KEY'
SHORT_ID='$SHORT_ID'
SNI='$SNI'
PORT='$PORT'
EOF
}

write_config() {
  say "Пишу настройки сервера в $CONFIG"
  mkdir -p "$STATE_DIR"
  cat >"$CONFIG" <<EOF
{
  "log": { "loglevel": "warning" },
  "inbounds": [
    {
      "tag": "vless-reality",
      "listen": "0.0.0.0",
      "port": $PORT,
      "protocol": "vless",
      "settings": {
        "clients": [ { "id": "$UUID", "flow": "xtls-rprx-vision" } ],
        "decryption": "none"
      },
      "streamSettings": {
        "network": "tcp",
        "security": "reality",
        "realitySettings": {
          "dest": "$SNI:443",
          "serverNames": [ "$SNI" ],
          "privateKey": "$PRIVATE_KEY",
          "shortIds": [ "$SHORT_ID" ]
        }
      },
      "sniffing": { "enabled": true, "destOverride": [ "http", "tls", "quic" ], "routeOnly": true }
    }
  ],
  "outbounds": [
    { "tag": "direct", "protocol": "freedom" },
    { "tag": "block", "protocol": "blackhole" }
  ],
  "routing": {
    "rules": [
      { "type": "field", "ip": [ "geoip:private" ], "outboundTag": "block" },
      { "type": "field", "protocol": [ "bittorrent" ], "outboundTag": "block" }
    ]
  }
}
EOF
  # Служба Xray работает не от root (пользователь xray в новых установках, nobody в старых):
  # она должна читать config.json, а ключи для телефона (vpn-client.env, link.txt) — только root.
  if getent group xray >/dev/null; then
    chgrp xray "$STATE_DIR" "$CONFIG"; chmod 750 "$STATE_DIR"; chmod 640 "$CONFIG"
  else
    chmod 755 "$STATE_DIR"; chmod 644 "$CONFIG"
  fi
  "$XRAY_BIN" run -test -c "$CONFIG" >/dev/null || die "Xray не принял настройки ($CONFIG)."
}

tune_system() {
  [ "$TEST_MODE" = 1 ] && return
  say "Включаю BBR (быстрее на плохих каналах) и открываю порт $PORT"
  cat >/etc/sysctl.d/99-vpn-bbr.conf <<EOF
net.core.default_qdisc=fq
net.ipv4.tcp_congestion_control=bbr
EOF
  sysctl --system >/dev/null 2>&1 || true
  if command -v ufw >/dev/null && ufw status | grep -q "Status: active"; then
    ufw allow "$PORT"/tcp >/dev/null
  fi
}

start_xray() {
  [ "$TEST_MODE" = 1 ] && return
  say "Запускаю Xray"
  systemctl enable xray >/dev/null 2>&1 || true
  systemctl restart xray
  sleep 1
  systemctl is-active --quiet xray || die "Xray не запустился. Подробности: journalctl -u xray -n 50"
}

server_info() {
  if [ "$TEST_MODE" = 1 ]; then
    IP="203.0.113.10"; CC="DE"; TZ_NAME="Europe/Berlin"; ORG="test"; return
  fi
  IP="$(curl -4 -fsS -m 10 https://api.ipify.org || curl -4 -fsS -m 10 https://ifconfig.me || true)"
  [ -n "$IP" ] || die "не удалось узнать внешний IP сервера."
  local geo
  geo="$(curl -fsS -m 10 "https://ipinfo.io/$IP/json" || true)"
  CC="$(printf '%s' "$geo" | sed -n 's/.*"country": *"\([A-Z]*\)".*/\1/p' | head -1)"
  TZ_NAME="$(printf '%s' "$geo" | sed -n 's/.*"timezone": *"\([^"]*\)".*/\1/p' | head -1)"
  ORG="$(printf '%s' "$geo" | sed -n 's/.*"org": *"\([^"]*\)".*/\1/p' | head -1)"
}

print_result() {
  local name="VPN-${CC:-XX}"
  LINK="vless://$UUID@$IP:$PORT?encryption=none&flow=xtls-rprx-vision&security=reality&sni=$SNI&fp=chrome&pbk=$PUBLIC_KEY&sid=$SHORT_ID&type=tcp&headerType=none#$name"
  umask 077
  printf '%s\n' "$LINK" >"$STATE_DIR/link.txt"
  if command -v qrencode >/dev/null; then
    qrencode -o /root/vpn-qr.png -s 8 "$LINK" 2>/dev/null || true
  fi

  say "Готово. Сервер: $IP, страна: ${CC:-?}${ORG:+, сеть: $ORG}"
  echo
  echo "Ссылка для Hiddify (скопируйте целиком, это ваш личный ключ — никому не отправляйте):"
  echo
  echo "$LINK"
  echo
  if command -v qrencode >/dev/null; then
    echo "Или отсканируйте QR-код в Hiddify (кнопка «+» → «Сканировать QR-код»):"
    qrencode -t ANSIUTF8 "$LINK"
  fi
  echo
  echo "На iPhone поставьте вручную (Настройки → Основные):"
  local city="${TZ_NAME##*/}"; city="${city//_/ }"
  echo "  • Дата и время → «Автоматически» выкл → Часовой пояс → в поиске: ${city:-город страны сервера}${TZ_NAME:+ ($TZ_NAME)}"
  echo "  • Язык и регион → Регион: страна ${CC:-сервера}"
  echo
  echo "Показать ссылку ещё раз:  sudo cat $STATE_DIR/link.txt"
}

main() {
  need_root
  if [ "${1:-}" = show ]; then
    [ -f "$STATE" ] || die "сервер ещё не установлен — запустите скрипт без 'show'."
    # shellcheck disable=SC1090
    . "$STATE"
    server_info
    print_result
    return
  fi
  install_packages
  install_xray
  make_keys
  write_config
  tune_system
  start_xray
  server_info
  print_result
}

main "$@"
