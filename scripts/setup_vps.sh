#!/usr/bin/env bash
# ============================================================
# Stream Bot — VPS Setup Script
# Prepares an Ubuntu/Debian VPS to run the bot:
# - Installs system dependencies (Python, ffmpeg, git, etc.)
# - Sets up the Squid proxy (optional, secure with password)
# - Creates the service user and project directory
# ============================================================

set -Eeuo pipefail

# --- Configuration ---
APP_USER="botuser"
APP_DIR="/opt/stream-bot"
SQUID_PORT=3128
SQUID_USER="proxyuser"

# Colors for output
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
NC='\033[0m' # No Color

log_info() { echo -e "${GREEN}[INFO]${NC} $1"; }
log_warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }

# --- Must run as root ---
if [[ $EUID -ne 0 ]]; then
   log_error "This script must be run as root (use sudo)."
   exit 1
fi

log_info "Starting VPS setup for Stream Bot..."

# ------------------------------------------------------------
# 1. System Updates & Dependencies
# ------------------------------------------------------------
log_info "Updating package lists..."
apt-get update -qq

log_info "Installing core dependencies..."
# python3-venv is needed for virtual environments
# ffmpeg is needed for merging HLS/DASH streams via yt-dlp
# libxml2/libxslt are for lxml (BeautifulSoup parser)
apt-get install -y -qq \
    python3 python3-pip python3-venv python3-dev \
    build-essential libssl-dev libffi-dev \
    ffmpeg aria2 \
    curl wget git unzip \
    libxml2-dev libxslt1-dev \
    openssl iptables

# ------------------------------------------------------------
# 2. Create Service User
# ------------------------------------------------------------
if id "$APP_USER" &>/dev/null; then
    log_info "User $APP_USER already exists."
else
    log_info "Creating system user: $APP_USER..."
    useradd -r -m -d "/home/$APP_USER" -s /bin/bash "$APP_USER"
fi

# ------------------------------------------------------------
# 3. Setup Squid Proxy (Optional but recommended for scraping)
# ------------------------------------------------------------
log_info "Setting up Squid HTTP Proxy..."
apt-get install -y -qq squid apache2-utils

# Generate a random password
SQUID_PASSWORD=$(openssl rand -hex 16)

# Create password file
htpasswd -bc /etc/squid/passwd "$SQUID_USER" "$SQUID_PASSWORD"
chown proxy:proxy /etc/squid/passwd
chmod 640 /etc/squid/passwd

# Backup original config
cp /etc/squid/squid.conf "/etc/squid/squid.conf.bak.$(date +%s)"

# Write new config
cat > /etc/squid/squid.conf <<EOF
http_port $SQUID_PORT
visible_hostname stream-bot-proxy

auth_param basic program /usr/lib/squid/basic_ncsa_auth /etc/squid/passwd
auth_param basic realm StreamBotProxy
auth_param basic credentialsttl 2 hours

acl authenticated proxy_auth REQUIRED
acl SSL_ports port 443
acl Safe_ports port 80
acl Safe_ports port 443
acl CONNECT method CONNECT

http_access deny !Safe_ports
http_access deny CONNECT !SSL_ports
http_access allow authenticated
http_access deny all

via off
forwarded_for delete
EOF

# Validate and restart
squid -k parse
systemctl enable squid
systemctl restart squid

# Open firewall port
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
    ufw allow "$SQUID_PORT/tcp"
fi
if command -v iptables >/dev/null 2>&1; then
    iptables -I INPUT 1 -p tcp --dport "$SQUID_PORT" -j ACCEPT || true
fi

PUBLIC_IP=$(curl -4fsS --max-time 15 https://api.ipify.org || echo "YOUR_VPS_IP")

log_info "Squid proxy configured."
echo -e "${YELLOW}Proxy URL:${NC} http://$SQUID_USER:$SQUID_PASSWORD@$PUBLIC_IP:$SQUID_PORT"
echo -e "${YELLOW}(Save this for your .env file)${NC}"

# ------------------------------------------------------------
# 4. Setup Application Directory
# ------------------------------------------------------------
log_info "Setting up app directory at $APP_DIR..."
mkdir -p "$APP_DIR"
chown -R "$APP_USER:$APP_USER" "$APP_DIR"

# ------------------------------------------------------------
# 5. Python Environment
# ------------------------------------------------------------
log_info "Creating Python virtual environment..."
sudo -u "$APP_USER" python3 -m venv "$APP_DIR/.venv"

log_info "Installing Python dependencies..."
# Assuming requirements.txt is already in the app dir (will be uploaded via git/scp)
if [ -f "$APP_DIR/requirements.txt" ]; then
    sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install --upgrade pip
    sudo -u "$APP_USER" "$APP_DIR/.venv/bin/pip" install -r "$APP_DIR/requirements.txt"
    
    log_info "Installing Playwright Chromium browser..."
    # Need to install deps as root, then browser as user
    "$APP_DIR/.venv/bin/playwright" install-deps chromium
    sudo -u "$APP_USER" "$APP_DIR/.venv/bin/playwright" install chromium
else
    log_warn "requirements.txt not found in $APP_DIR. Skipping pip install."
    log_warn "Please upload your project files and run: pip install -r requirements.txt"
fi

# ------------------------------------------------------------
# 6. Final Instructions
# ------------------------------------------------------------
echo ""
log_info "=================================================="
log_info " VPS Setup Complete! "
log_info "=================================================="
echo "Next steps:"
echo "1. Clone or upload your bot code to: $APP_DIR"
echo "2. Copy '.env.example' to '.env' and fill in your BOT_TOKEN"
echo "   (You can use the proxy URL printed above)"
echo "3. Run the bot manually to test:"
echo "   sudo -u $APP_USER bash -c 'cd $APP_DIR && .venv/bin/python -m app.main'"
echo "4. Set up the systemd service to run it 24/7."
echo ""