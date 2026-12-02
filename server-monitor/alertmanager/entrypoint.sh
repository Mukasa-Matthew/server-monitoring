#!/bin/sh
# Builds the real config from .env values. Without them, alerts are held, not sent.
set -e
if [ -n "$TELEGRAM_BOT_TOKEN" ] && [ -n "$TELEGRAM_CHAT_ID" ]; then
  printf '%s' "$TELEGRAM_BOT_TOKEN" > /tmp/telegram_token
  sed "s/__CHAT_ID__/$TELEGRAM_CHAT_ID/" /etc/alertmanager/alertmanager.tmpl.yml > /tmp/alertmanager.yml
else
  echo "TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID not set: alerts will not be delivered" >&2
  printf 'route:\n  receiver: none\nreceivers:\n  - name: none\n' > /tmp/alertmanager.yml
fi
exec /bin/alertmanager --config.file=/tmp/alertmanager.yml --storage.path=/alertmanager "$@"
