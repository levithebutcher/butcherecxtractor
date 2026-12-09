#!/usr/bin/env bash
# ============================================================
# Stream Bot — SQLite Database Backup Script
# Safely copies the DB and compresses it. Keeps last N days.
# ============================================================

set -Eeuo pipefail

# --- Configuration ---
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(dirname "$SCRIPT_DIR")"

DB_PATH="${PROJECT_ROOT}/data/bot.db"
BACKUP_DIR="${PROJECT_ROOT}/data/backups"
MAX_BACKUPS=7  # Keep 1 week of daily backups

# Colors
GREEN='\033[0;32m'
RED='\033[0;31m'
NC='\033[0m'

log_info() { echo -e "${GREEN}[INFO]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }

# --- Checks ---
if [ ! -f "$DB_PATH" ]; then
    log_error "Database not found at $DB_PATH. Nothing to backup."
    exit 1
fi

mkdir -p "$BACKUP_DIR"

# --- Generate Filename ---
DATE_STR=$(date +"%Y-%m-%d_%H-%M-%S")
BACKUP_FILE="${BACKUP_DIR}/bot_${DATE_STR}.db.gz"

log_info "Starting backup of $DB_PATH..."

# --- Safe Backup using SQLite .backup command ---
# This prevents corruption if the bot is actively writing to the DB.
if command -v sqlite3 >/dev/null 2>&1; then
    # Create a temporary consistent snapshot
    TEMP_DB="${BACKUP_DIR}/temp_snapshot.db"
    sqlite3 "$DB_PATH" ".backup '$TEMP_DB'"
    
    # Compress the snapshot
    gzip -c "$TEMP_DB" > "$BACKUP_FILE"
    
    # Clean up temp file
    rm -f "$TEMP_DB"
else
    # Fallback: simple copy (might fail if db is locked, but works in a pinch)
    log_info "sqlite3 command not found. Using simple copy fallback."
    cp "$DB_PATH" "${BACKUP_DIR}/temp_copy.db"
    gzip -c "${BACKUP_DIR}/temp_copy.db" > "$BACKUP_FILE"
    rm -f "${BACKUP_DIR}/temp_copy.db"
fi

if [ -f "$BACKUP_FILE" ]; then
    log_info "Backup created: $BACKUP_FILE"
else
    log_error "Backup failed!"
    exit 1
fi

# --- Cleanup Old Backups ---
log_info "Cleaning up backups older than $MAX_BACKUPS files..."
# List files newest first, skip the first N, delete the rest
ls -1t "${BACKUP_DIR}"/bot_*.db.gz 2>/dev/null | tail -n +$((MAX_BACKUPS + 1)) | while read -r old_file; do
    rm -f "$old_file"
    log_info "Deleted old backup: $old_file"
done

log_info "Backup process completed successfully."