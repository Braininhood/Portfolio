#!/bin/sh
cd "$(dirname "$0")" || exit 1

if [ -x ./SystemMonitor ]; then
    exec ./SystemMonitor
fi
if [ -x ./dist/SystemMonitor/SystemMonitor ]; then
    exec ./dist/SystemMonitor/SystemMonitor
fi
if [ -x ./stick/SystemMonitor ]; then
    exec ./stick/SystemMonitor
fi
if command -v python3 >/dev/null 2>&1; then
    exec python3 gui.py
fi

echo "System Monitor was not found."
echo "On Linux, build it on this computer, then copy the whole dist/SystemMonitor folder."
exit 1
