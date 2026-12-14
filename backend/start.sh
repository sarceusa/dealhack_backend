
#!/usr/bin/env bash

set -u

# Start Celery worker
celery -A config worker --loglevel=INFO --concurrency=1 &
CELERY_PID=$!

# Start Django web server
gunicorn config.wsgi:application --bind 0.0.0.0:8000 --workers 2 --timeout 120 &
GUNICORN_PID=$!

# Stop both processes when Railway shuts down
cleanup() {
    kill -TERM "$CELERY_PID" "$GUNICORN_PID" 2>/dev/null || true
    wait "$CELERY_PID" 2>/dev/null || true
    wait "$GUNICORN_PID" 2>/dev/null || true
}

trap cleanup SIGTERM SIGINT

# If either process exits, stop the other
wait -n "$CELERY_PID" "$GUNICORN_PID"
STATUS=$?

cleanup
exit "$STATUS"
