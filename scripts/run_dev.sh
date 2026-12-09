#!/usr/bin/env bash
# ============================================================
# Stream Bot — Local Development Runner
# Activates the virtual environment, loads .env, and starts the bot.
# ============================================================

set -Eeuo pipefail

# Get the directory where this script is located
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

cd "$PROJECT_ROOT"

# Colors
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m'

# --- Check for .env ---
if [ ! -f ".env" ]; then
    echo -e "${RED}[ERROR]${NC} .env file not found!"
    echo -e "Please copy .env.example to .env and fill in your credentials:"
    echo -e "  cp .env.example .env"
    exit 1
fi

# --- Check for virtual environment ---
if [ ! -d ".venv" ]; then
    echo -e "${YELLOW}[WARN]${NC} Virtual environment (.venv) not found."
    echo -e "Creating a new one..."
    python3 -m venv .venv
    echo -e "Installing dependencies..."
    .venv/bin/pip install --upgrade pip
    .venv/bin/pip install -r requirements.txt
    echo -e "${GREEN}[INFO]${NC} Environment ready."
fi

# --- Activate venv ---
echo -e "${GREEN}[INFO]${NC} Activating virtual environment..."
source .venv/bin/activate

# --- Ensure Playwright browsers are installed (optional check) ---
# We do a quick check; if it fails, we install.
if ! .venv/bin/python -c "from playwright.sync_api import sync_playwright" 2>/dev/null; then
    echo -e "${YELLOW}[WARN]${NC} Playwright not found in venv. Installing..."
    pip install playwright
    playwright install chromium
fi

# --- Start the bot ---
echo -e "${GREEN}[INFO]${NC} Starting Stream Bot in Development Mode..."
echo -e "${YELLOW}Press Ctrl+C to stop.${NC}"
echo "--------------------------------------------------------"

# Run using python -m to ensure the root is in sys.path
# The bot handles its own logging config in app/main.py
python -m app.main