#!/usr/bin/env bash
set -euo pipefail

echo "=== FKMAIL Plug-and-Play Installer (Linux / Android Termux) ==="

if ! command -v python3 >/dev/null 2>&1; then
  if command -v pkg >/dev/null 2>&1; then
    echo "[Termux] Installing python..."
    pkg update -y && pkg install -y python
  else
    echo "Error: python3 is required. Please install python3 first."
    exit 1
  fi
fi

if [ ! -f fkmail.config.json ]; then
  cp fkmail.config.example.json fkmail.config.json
  echo "Created fkmail.config.json from template. Edit it with your domain, allowed emails, and SMTP/Postal credentials."
fi

if [ ! -f .env ]; then
  cp .env.example .env
  echo "Created .env from template."
fi

echo "Starting FKMAIL on port $(grep -E '^PORT=' .env | cut -d= -f2 || echo 8025)..."
exec python3 server.py
