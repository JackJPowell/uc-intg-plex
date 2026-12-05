#!/bin/bash
set -e

cd /app
exec /opt/venv/bin/python -u intg-plex/driver.py "$@"
