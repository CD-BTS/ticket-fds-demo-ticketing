#!/usr/bin/env sh
# deploy/.env를 새 난수로 만든다 (#65). 이미 있으면 덮어쓰지 않는다.
#   ./generate-secrets.sh <도메인> [hCaptcha site key] [hCaptcha secret]
# 관리자 키 원문은 한 번만 화면에 출력되고 파일에는 해시만 저장된다. 출력된 키를 안전한 곳에 보관한다.
# 필요한 도구: openssl, sha256sum (Linux 기본, Windows는 Git Bash)
set -eu
cd "$(dirname "$0")"
if [ -e .env ]; then echo "deploy/.env가 이미 있습니다. 덮어쓰지 않습니다." >&2; exit 1; fi
if [ $# -lt 1 ]; then echo "사용법: $0 <도메인> [hCaptcha site key] [hCaptcha secret]" >&2; exit 1; fi

rand() { openssl rand -hex 32; }
sha() { printf '%s' "$1" | sha256sum | cut -d' ' -f1; }

service_key="$(rand)"
admin_key="$(rand)"
umask 077
cat > .env <<ENV
SERVER_NAME=$1
HTTP_PORT=80
HTTPS_PORT=443
ADMIN_PORT=8088
ADMIN_REPO=../../ticket-fds-admin
AI_REPO=../../ticket-fds-ai
DEMO_DB_PASSWORD=$(rand)
DEMO_DB_ROOT_PASSWORD=$(rand)
BTS_DB_PASSWORD=$(rand)
BTS_DB_ROOT_PASSWORD=$(rand)
REDIS_PASSWORD=$(rand)
BTS_SERVICE_KEY=$service_key
BTS_SERVICE_KEY_SHA256=$(sha "$service_key")
BTS_ADMIN_KEY_SHA256=$(sha "$admin_key")
TICKET_SECRET_KEY=$(openssl rand -base64 32)
BTS_PSEUDONYM_KEY=$(openssl rand -base64 32)
GATE_API_KEY=$(rand)
CAPTCHA_MODE=hcaptcha
HCAPTCHA_SITE_KEY=${2:-}
HCAPTCHA_SECRET=${3:-}
ENV
echo "deploy/.env를 만들었습니다 (권한 600)."
echo "관리자 키 (관리자 화면 로그인용, 다시 출력되지 않습니다): $admin_key"
if [ -z "${2:-}" ]; then echo "HCAPTCHA_SITE_KEY, HCAPTCHA_SECRET을 deploy/.env에 채워야 기동됩니다." >&2; fi
