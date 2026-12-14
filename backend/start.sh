
#!/usr/bin/env bash

set -u

echo "Starting DealHack services..."

# 1. Start Celery worker
celery -A config worker \
    --loglevel=INFO \
    --concurrency=1 &
WORKER_PID=$!

# 2. Start Celery Beat scheduler
celery -A config beat \
    --loglevel=INFO \
    --schedule=/tmp/celerybeat-schedule &
BEAT_PID=$!

# 3. Start Django / Gunicorn
gunicorn config.wsgi:application \
    --bind 0.0.0.0:8000 \
    --workers 2 \
    --timeout 120 &
WEB_PID=$!

echo "Celery Worker PID: $WORKER_PID"
echo "Celery Beat PID: $BEAT_PID"
echo "Gunicorn PID: $WEB_PID"

# Graceful shutdown
cleanup() {
    echo "Stopping DealHack services..."

    kill -TERM "$WORKER_PID" "$BEAT_PID" "$WEB_PID" 2>/dev/null || true

    wait "$WORKER_PID" 2>/dev/null || true
    wait "$BEAT_PID" 2>/dev/null || true
    wait "$WEB_PID" 2>/dev/null || true
}

trap cleanup SIGTERM SIGINT

# If any main process exits, stop the remaining processes
wait -n "$WORKER_PID" "$BEAT_PID" "$WEB_PID"
STATUS=$?

cleanup

exit "$STATUS"
