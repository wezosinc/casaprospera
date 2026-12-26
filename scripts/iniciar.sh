#!/bin/sh
# Início do container. Com DEMO=1, o banco é temporário e recriado a cada início.
set -e

PORT="${PORT:-8000}"

if [ "$DEMO" = "1" ]; then
  python manage.py prepare_demo
  # Um processo só: o SQLite temporário é dele, e a memória é pouca.
  exec gunicorn config.wsgi:application --bind "0.0.0.0:$PORT" \
    --workers 1 --threads 8 --access-logfile - \
    --logger-class config.gunicorn_logger.SafeLogger
fi

python manage.py migrate --noinput
exec gunicorn config.wsgi:application --bind "0.0.0.0:$PORT" \
  --workers 3 --access-logfile - \
  --logger-class config.gunicorn_logger.SafeLogger
