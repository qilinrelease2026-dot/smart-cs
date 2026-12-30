#!/usr/bin/env bash
# SmartCS one-click cloud deploy (Ubuntu 22.04 / Debian 12)
# Deploys the FastAPI backend + this English landing page behind nginx with free HTTPS.
#
# Usage:
#   sudo bash deploy.sh --domain cs.example.com --email you@example.com
#
# Options:
#   --domain   Domain pointing to this server (required)
#   --email    Email for Let's Encrypt cert expiry notices (required)
#   --repo     Git repo URL (default: the public SmartCS repo)
#   --branch   Git branch (default: main)
#   --dir      Install directory (default: /opt/smart-cs)
#   --port     Backend local port (default: 8765)
#   --landing  Landing page mode: "same" = at domain root, "sub" = at /go, "off" = skip (default: same)
#   --help     Show this help
#
# Idempotent: safe to run more than once. Re-running pulls the latest code and
# re-applies config without wiping the database or the secret key.
set -euo pipefail

REPO="https://github.com/qilinrelease2026-dot/smart-cs.git"
BRANCH="main"
DIR="/opt/smart-cs"
PORT="8765"
DOMAIN=""
EMAIL=""
LANDING="same"

log() { printf '\033[1;34m[deploy]\033[0m %s\n' "$*"; }
fail() { printf '\033[1;31m[error]\033[0m %s\n' "$*" >&2; exit 1; }

usage() { sed -n '2,22p' "$0" | sed 's/^# \{0,1\}//'; exit 0; }

while [[ $# -gt 0 ]]; do
  case "$1" in
    --domain)  DOMAIN="${2:-}"; shift 2;;
    --email)   EMAIL="${2:-}"; shift 2;;
    --repo)    REPO="${2:-}"; shift 2;;
    --branch)  BRANCH="${2:-}"; shift 2;;
    --dir)     DIR="${2:-}"; shift 2;;
    --port)    PORT="${2:-}"; shift 2;;
    --landing) LANDING="${2:-}"; shift 2;;
    --help|-h) usage;;
    *) fail "Unknown option: $1 (try --help)";;
  esac
done

[[ -n "$DOMAIN" ]] || fail "--domain is required"
[[ -n "$EMAIL" ]] || fail "--email is required"
[[ "$DOMAIN" =~ ^[A-Za-z0-9.-]+\.[A-Za-z]{2,}$ ]] || fail "--domain looks invalid: $DOMAIN"
[[ "$EMAIL" == *"@"*"."* ]] || fail "--email looks invalid: $EMAIL"
[[ "$LANDING" == "same" || "$LANDING" == "sub" || "$LANDING" == "off" ]] || fail "--landing must be same|sub|off"
[[ "$(id -u)" -eq 0 ]] || fail "Run as root (sudo bash $0 ...)"

log "Domain: $DOMAIN | Email: $EMAIL | Dir: $DIR | Port: $PORT | Landing: $LANDING"

# 1) packages
log "Installing system packages"
export DEBIAN_FRONTEND=noninteractive
apt-get update -qq
apt-get install -y -qq python3 python3-venv python3-pip nginx certbot python3-certbot-nginx git curl rsync >/dev/null

# 2) get code (idempotent)
if [[ -d "$DIR/.git" ]]; then
  log "Pulling latest code in $DIR"
  git -C "$DIR" fetch --quiet origin
  [[ -z "$(git -C "$DIR" status --porcelain --untracked-files=no)" ]] || fail "Tracked changes exist; back up or commit before deploying"
  [[ "$(git -C "$DIR" symbolic-ref --short HEAD)" == "$BRANCH" ]] || fail "Checkout branch mismatch"
  git -C "$DIR" merge --ff-only "origin/$BRANCH" >/dev/null
else
  log "Cloning $REPO ($BRANCH) into $DIR"
  git clone --quiet --depth 1 --branch "$BRANCH" "$REPO" "$DIR"
fi
[[ -f "$DIR/backend/main.py" ]] || fail "backend/main.py not found after fetching code — wrong repo/branch?"

# 3) python env
log "Preparing Python virtualenv and dependencies"
cd "$DIR/backend"
if [[ ! -x .venv/bin/python ]]; then
  python3 -m venv .venv
fi
.venv/bin/pip install --quiet --upgrade pip
.venv/bin/pip install --quiet -r requirements.txt
id smartcs >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin smartcs
install -d -m 700 -o smartcs -g smartcs "$DIR/backend/data"
chown -R smartcs:smartcs "$DIR/backend/data"
# The systemd process initializes the database itself, after loading
# /etc/smartcs.env, so CS_ADMIN_PASSWORD/CS_DATA_DIR are honored consistently.
# Never print the password or source the optional environment file as shell code.
if [[ -e /etc/smartcs.env ]]; then
  [[ -f /etc/smartcs.env && ! -L /etc/smartcs.env ]] || fail "Configuration file must be a regular file"
  chown root:root /etc/smartcs.env
  chmod 600 /etc/smartcs.env
fi

# Secret-key and admin-password creation are performed by the service
# under its own account. Preserve any existing data directory on update.

# 4) systemd service
SERVICE="smartcs"
log "Writing systemd service ($SERVICE)"
cat > "/etc/systemd/system/$SERVICE.service" <<EOF
[Unit]
Description=SmartCS Customer Service Backend
After=network.target

[Service]
Type=simple
User=smartcs
Group=smartcs
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
ReadWritePaths=$DIR/backend/data
WorkingDirectory=$DIR/backend
Environment=PATH=$DIR/backend/.venv/bin
Environment=PUBLIC_BASE_URL=https://$DOMAIN
Environment=CS_PORT=$PORT
EnvironmentFile=-/etc/smartcs.env
ExecStart=$DIR/backend/.venv/bin/uvicorn main:app --host 127.0.0.1 --port $PORT
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable "$SERVICE" >/dev/null 2>&1 || true
systemctl restart "$SERVICE"
sleep 2
systemctl is-active --quiet "$SERVICE" || { journalctl -u "$SERVICE" -n 30 --no-pager; fail "$SERVICE failed to start"; }
log "Backend is running"

# 5) landing page files
LANDING_DIR="$DIR/hosting"
if [[ "$LANDING" != "off" ]]; then
  [[ -f "$LANDING_DIR/index.html" ]] || fail "hosting/index.html not found — landing files missing in repo"
  log "Landing page found at $LANDING_DIR/index.html (mode: $LANDING)"
fi

# 6) nginx config
NGINX_SITE="/etc/nginx/sites-available/$SERVICE"
CERT_DIR="/etc/letsencrypt/live/$DOMAIN"
HAS_CERT=0
[[ -f "$CERT_DIR/fullchain.pem" && -f "$CERT_DIR/privkey.pem" ]] && HAS_CERT=1
log "Writing nginx site config (certificate present: $HAS_CERT)"

# The backend itself serves /, /admin, /widget.js, /widget-demo.html,
# /manifest.webmanifest, /mobile and all /api/* routes. So we proxy everything
# to the backend by default, and only override the landing page path.
if [[ "$LANDING" == "same" ]]; then
  LOCATION_BLOCK='
    # Marketing page at domain root; the app console moves to /admin (backend).
    location = / { alias '$LANDING_DIR'/index.html; default_type text/html; }
    location / { proxy_pass http://127.0.0.1:'$PORT'; include /etc/nginx/snippets/smartcs_proxy.conf; }'
elif [[ "$LANDING" == "sub" ]]; then
  LOCATION_BLOCK='
    # Marketing page at /go/; backend keeps the domain root (original behavior).
    location = /go { return 301 /go/; }
    location /go/ { alias '$LANDING_DIR'/; default_type text/html; }
    location / { proxy_pass http://127.0.0.1:'$PORT'; include /etc/nginx/snippets/smartcs_proxy.conf; }'
else
  LOCATION_BLOCK='
    location / { proxy_pass http://127.0.0.1:'$PORT'; include /etc/nginx/snippets/smartcs_proxy.conf; }'
fi

cat > /etc/nginx/snippets/smartcs_proxy.conf <<'EOF'
proxy_set_header Host $host;
proxy_set_header X-Real-IP $remote_addr;
proxy_set_header X-Forwarded-For $remote_addr;
client_max_body_size 3m;
proxy_set_header X-Forwarded-Proto $scheme;
proxy_http_version 1.1;
proxy_read_timeout 120s;
EOF

# Build SSL settings as a separate snippet so it is present on every re-run.
# Never rely on certbot to rewrite our site config — that made HTTPS fragile
# when the script was re-run (a fresh 80-only block wiped certbot's SSL lines).
SSL_SNIPPET="/etc/nginx/snippets/smartcs_ssl.conf"
{
  echo "ssl_certificate $CERT_DIR/fullchain.pem;"
  echo "ssl_certificate_key $CERT_DIR/privkey.pem;"
  [[ -f /etc/letsencrypt/options-ssl-nginx.conf ]] && echo "include /etc/letsencrypt/options-ssl-nginx.conf;"
  [[ -f /etc/letsencrypt/ssl-dhparams.pem ]] && echo "ssl_dhparam /etc/letsencrypt/ssl-dhparams.pem;"
} > "$SSL_SNIPPET"

if [[ "$HAS_CERT" -eq 1 ]]; then
  # Full HTTPS config written by us — stable across re-runs.
  cat > "$NGINX_SITE" <<EOF
server {
    listen 80;
    server_name $DOMAIN;
    return 301 https://\$host\$request_uri;
}
server {
    listen 443 ssl http2;
    server_name $DOMAIN;
    include /etc/nginx/snippets/smartcs_ssl.conf;
$LOCATION_BLOCK
}
EOF
else
  # HTTP only first — certbot needs port 80 to solve the challenge.
  cat > "$NGINX_SITE" <<EOF
server {
    listen 80;
    server_name $DOMAIN;
$LOCATION_BLOCK
}
EOF
fi
ln -sfn "$NGINX_SITE" /etc/nginx/sites-enabled/"$SERVICE"
nginx -t || fail "nginx config test failed"
systemctl reload nginx

# 7) HTTPS via certbot — only on first run.
if [[ "$HAS_CERT" -eq 1 ]]; then
  log "HTTPS certificate already exists for $DOMAIN — keeping it, skipping issuance"
else
  log "Requesting free HTTPS certificate from Let's Encrypt"
  certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "$EMAIL" --redirect || fail "certbot failed — check that $DOMAIN resolves to this server and ports 80/443 are open"
fi
nginx -t && systemctl reload nginx

# 8) verify
log "Verifying"
HTTP_CODE="$(curl -s -o /dev/null -w '%{http_code}' "https://$DOMAIN/" || echo 000)"
log "https://$DOMAIN/ -> HTTP $HTTP_CODE"
if [[ "$LANDING" == "sub" ]]; then
  GO_CODE="$(curl -s -o /dev/null -w '%{http_code}' "https://$DOMAIN/go/" || echo 000)"
  log "https://$DOMAIN/go/ -> HTTP $GO_CODE"
fi
API_CODE="$(curl -s -o /dev/null -w '%{http_code}' "https://$DOMAIN/api/widget/config?key=__healthcheck__" || echo 000)"
log "widget config endpoint -> HTTP $API_CODE (400/401/404 all mean the API is reachable)"

cat <<EOF

$(printf '\033[1;32m[done]\033[0m') SmartCS deployed.
  Landing page : https://$DOMAIN/$( [[ "$LANDING" == "sub" ]] && echo 'go/' || true )
  Admin console: https://$DOMAIN/admin   (password set by CS_ADMIN_PASSWORD, otherwise generated in data/admin-initial-password.txt)
  Mobile       : https://$DOMAIN/mobile

Next: log into /admin, use the generated setup password, then create a store and
paste the widget key into the seller's website. See DEPLOY.md for details.
EOF
