#!/usr/bin/env bash
set -e
cd "$(dirname "$0")"
PYTHON=/opt/homebrew/bin/python3

# Install deps if needed
$PYTHON -c "import flask, rumps" 2>/dev/null || pip3 install flask rumps --break-system-packages -q

# Kill any previous instances
lsof -ti :8080 | xargs kill -9 2>/dev/null || true
pkill -f "menubar.py" 2>/dev/null || true
sleep 0.5

echo "Starting Flask dashboard on http://localhost:8080 ..."
PORT=8080 nohup $PYTHON app.py > /tmp/claude-flask.log 2>&1 &
echo "  Flask PID: $!"

sleep 2

echo "Starting menubar app..."
nohup $PYTHON menubar.py > /tmp/claude-menubar.log 2>&1 &
echo "  Menubar PID: $!"

sleep 1
open http://localhost:8080

echo ""
echo "Both running. Logs:"
echo "  Flask:   tail -f /tmp/claude-flask.log"
echo "  Menubar: tail -f /tmp/claude-menubar.log"
echo ""
echo "To stop: pkill -f 'app.py|menubar.py'"
