#!/usr/bin/env bash
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export PYTHONPATH="${SCRIPT_DIR}:${PYTHONPATH:-}"
cd "$SCRIPT_DIR"

# Ensure persistent data and permanent scheme assets directories exist on Azure /home
mkdir -p /home/data /home/data/scheme_assets
export BECCI_SCHEME_ASSETS_DIR="${BECCI_SCHEME_ASSETS_DIR:-/home/data/scheme_assets}"

if [ -d ./data/scheme_assets ]; then
  echo "Syncing bundled permanent scheme assets (logos, banners, PDFs) to /home/data/scheme_assets..."
  cp -rn ./data/scheme_assets/. /home/data/scheme_assets/ 2>/dev/null || cp -r ./data/scheme_assets/. /home/data/scheme_assets/
fi

if [ ! -f /home/data/becci.db ] && [ -f ./data/becci.db ]; then
  echo "Initialising persistent database at /home/data/becci.db from bundle..."
  cp ./data/becci.db /home/data/becci.db
elif [ -f /home/data/becci.db ] && [ -f ./data/becci.db ]; then
  SCHEMES_CNT=$(python -c "import sqlite3; c=sqlite3.connect('/home/data/becci.db'); print(c.execute('SELECT count(*) FROM dir_gov_schemes').fetchone()[0])" 2>/dev/null || echo "0")
  if [ "$SCHEMES_CNT" -lt 200 ]; then
    echo "Backing up existing /home/data/becci.db and upgrading with 228-scheme directory database..."
    cp /home/data/becci.db "/home/data/becci.db.bak.$(date +%Y%m%d%H%M%S)"
    cp ./data/becci.db /home/data/becci.db
  fi
fi

# Persistent virtualenv on /home/data/venv (never wiped by ZipDeploy)
if [ ! -x /home/data/venv/bin/uvicorn ]; then
  echo "Installing dependencies into persistent /home/data/venv..."
  python -m venv /home/data/venv
  /home/data/venv/bin/pip install --no-cache-dir -q -r requirements.txt
else
  /home/data/venv/bin/python -c "import multipart" 2>/dev/null || /home/data/venv/bin/pip install --no-cache-dir -q "python-multipart>=0.0.12"
fi

exec /home/data/venv/bin/python -m uvicorn main:app --host 0.0.0.0 --port 8000
