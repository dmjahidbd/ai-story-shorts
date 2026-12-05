#!/bin/bash
# AI Content Platform — VPS Deployment Script
#
# This script sets up the full AI Content Platform on a VPS.
# It installs dependencies, configures the server, and sets up systemd service.
#
# Usage:
#   bash deploy.sh
#
# Prerequisites:
#   - Ubuntu/Debian-based VPS
#   - Python 3.10+ installed
#   - Git installed
#   - FFmpeg installed
#
# Environment variables (optional):
#   RENDER_TOKEN — secret token for render API authentication
#   STUDIO_AUTH_HASH — password hash for dashboard authentication
#   STUDIO_DB_PATH — custom database path
#   STUDIO_OUTPUT_DIR — custom output directory

set -euo pipefail

# Colors for output
RED='\033[0;31m'
GREEN='\033[0;32m'
YELLOW='\033[1;33m'
NC='\033[0m'

log_info() { echo -e "${GREEN}[INFO]${NC} $1"; }
log_warn() { echo -e "${YELLOW}[WARN]${NC} $1"; }
log_error() { echo -e "${RED}[ERROR]${NC} $1"; }

# Configuration
INSTALL_DIR="${INSTALL_DIR:-/opt/ai-story-shorts}"
PYTHON="${PYTHON:-python3}"
PIP="${PIP:-pip3}"
SERVICE_NAME="ai-story-shorts"
USER="${DEPLOY_USER:-$(whoami)}"

log_info "=== AI Content Platform VPS Deployment ==="
log_info "Install directory: $INSTALL_DIR"

# -------------------------------------------------------------------
# 1. Check prerequisites
# -------------------------------------------------------------------
log_info "Checking prerequisites..."

if ! command -v $PYTHON &> /dev/null; then
    log_error "Python 3.10+ not found. Install it first."
    exit 1
fi

PYTHON_VERSION=$($PYTHON --version 2>&1 | awk '{print $2}')
log_info "Python version: $PYTHON_VERSION"

if ! command -v ffmpeg &> /dev/null; then
    log_warn "FFmpeg not found. Installing..."
    sudo apt-get update
    sudo apt-get install -y ffmpeg
fi

FFMPEG_VERSION=$(ffmpeg -version 2>&1 | head -1)
log_info "FFmpeg: $FFMPEG_VERSION"

if ! command -v git &> /dev/null; then
    log_warn "Git not found. Installing..."
    sudo apt-get update
    sudo apt-get install -y git
fi

# -------------------------------------------------------------------
# 2. Clone or update repository
# -------------------------------------------------------------------
log_info "Setting up application directory..."

if [ -d "$INSTALL_DIR" ]; then
    log_info "Directory exists. Pulling latest changes..."
    cd "$INSTALL_DIR"
    git pull || true
else
    log_info "Cloning repository..."
    sudo mkdir -p "$INSTALL_DIR"
    sudo chown "$USER:$USER" "$INSTALL_DIR"
    if [ ! -f "$INSTALL_DIR/app/server.py" ]; then
        log_error "Application code not found at $INSTALL_DIR. Please copy the code first."
        exit 1
    fi
fi

cd "$INSTALL_DIR"

# -------------------------------------------------------------------
# 3. Install Python dependencies
# -------------------------------------------------------------------
log_info "Installing Python dependencies..."

if [ ! -d "$INSTALL_DIR/venv" ]; then
    log_info "Creating virtual environment..."
    $PYTHON -m venv "$INSTALL_DIR/venv"
fi

source "$INSTALL_DIR/venv/bin/activate"
log_info "Upgrading pip..."
$PIP install --upgrade pip

log_info "Installing requirements..."
if [ -f "$INSTALL_DIR/requirements.txt" ]; then
    $PIP install -r "$INSTALL_DIR/requirements.txt"
else
    log_error "requirements.txt not found!"
    exit 1
fi

# -------------------------------------------------------------------
# 4. Configure environment
# -------------------------------------------------------------------
log_info "Configuring environment..."

ENV_FILE="$INSTALL_DIR/.env"
if [ ! -f "$ENV_FILE" ]; then
    cat > "$ENV_FILE" << 'ENV_EOF'
# AI Content Platform VPS Configuration

# Render API token (generate with: python3 -c "import secrets; print(secrets.token_urlsafe(32))")
RENDER_TOKEN=

# Dashboard authentication (generate with: python3 app/server.py --hash-password)
STUDIO_AUTH_HASH=

# Server configuration
VPS_HOST=0.0.0.0
VPS_PORT=8000
STUDIO_HOST=0.0.0.0
STUDIO_PORT=8000

# Database path
STUDIO_DB_PATH=/opt/ai-story-shorts/data/platform.db

# Output directory
STUDIO_OUTPUT_DIR=/opt/ai-story-shorts/output

# Free-only mode (default: True)
FREE_ONLY_MODE=True
ENV_EOF
    sudo chown "$USER:$USER" "$ENV_FILE"
    chmod 600 "$ENV_FILE"
    log_info "Created $ENV_FILE — please edit it with your configuration."
fi

# -------------------------------------------------------------------
# 5. Create directories
# -------------------------------------------------------------------
log_info "Creating directories..."

mkdir -p "$INSTALL_DIR/data"
mkdir -p "$INSTALL_DIR/output/shorts"
mkdir -p "$INSTALL_DIR/output/long_video"
mkdir -p "$INSTALL_DIR/output/language"
mkdir -p "$INSTALL_DIR/logs"

# -------------------------------------------------------------------
# 6. Initialize database
# -------------------------------------------------------------------
log_info "Initializing database..."

cd "$INSTALL_DIR/app"
source "$INSTALL_DIR/venv/bin/activate"
$PYTHON -c "
import sys
sys.path.insert(0, '.')
from db import initialize_database
initialize_database()
print('Database initialized successfully')
"

# -------------------------------------------------------------------
# 7. Create systemd service
# -------------------------------------------------------------------
log_info "Creating systemd service..."

sudo tee /etc/systemd/system/$SERVICE_NAME.service > /dev/null << SERVICE_EOF
[Unit]
Description=AI Content Platform Server
After=network.target

[Service]
Type=simple
User=$USER
Group=$USER
WorkingDirectory=$INSTALL_DIR/app
Environment=PATH=$INSTALL_DIR/venv/bin:/usr/local/bin:/usr/bin:/bin
EnvironmentFile=$INSTALL_DIR/.env
ExecStart=$INSTALL_DIR/venv/bin/python -m uvicorn server:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips '*'
Restart=always
RestartSec=10
StandardOutput=append:$INSTALL_DIR/logs/server.log
StandardError=append:$INSTALL_DIR/logs/server.log

# Security hardening
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=read-only
ReadWritePaths=$INSTALL_DIR

[Install]
WantedBy=multi-user.target
SERVICE_EOF

sudo systemctl daemon-reload

# -------------------------------------------------------------------
# 8. Enable and start service
# -------------------------------------------------------------------
log_info "Enabling and starting service..."

sudo systemctl enable $SERVICE_NAME
sudo systemctl restart $SERVICE_NAME

sleep 2
if sudo systemctl is-active --quiet $SERVICE_NAME; then
    log_info "Service started successfully!"
else
    log_warn "Service may have failed. Check logs:"
    log_warn "  sudo journalctl -u $SERVICE_NAME -n 50"
fi

# -------------------------------------------------------------------
# 9. Setup firewall (optional)
# -------------------------------------------------------------------
if command -v ufw &> /dev/null; then
    log_info "Configuring firewall..."
    sudo ufw allow 8000/tcp || true
    sudo ufw reload || true
fi

# -------------------------------------------------------------------
# 10. Print summary
# -------------------------------------------------------------------
echo ""
log_info "=== Deployment Complete ==="
log_info "Installation directory: $INSTALL_DIR"
log_info "Dashboard URL: http://<your-vps-ip>:8000"
log_info "Health check: http://<your-vps-ip>:8000/api/platform/health"
log_info ""
log_info "Important next steps:"
log_info "1. Edit $INSTALL_DIR/.env with your configuration"
log_info "2. Set RENDER_TOKEN for API authentication"
log_info "3. Set STUDIO_AUTH_HASH for dashboard password"
log_info "4. Access the dashboard to configure API keys"
log_info "5. Connect your YouTube channel via OAuth"
log_info ""
log_info "Useful commands:"
log_info "  sudo systemctl status $SERVICE_NAME"
log_info "  sudo systemctl restart $SERVICE_NAME"
log_info "  sudo journalctl -u $SERVICE_NAME -f"
log_info "  tail -f $INSTALL_DIR/logs/server.log"
log_info ""
log_info "To update from GitHub:"
log_info "  cd $INSTALL_DIR && git pull && sudo systemctl restart $SERVICE_NAME"
