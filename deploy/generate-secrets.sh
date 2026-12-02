#!/usr/bin/env sh
# deploy/.env를 새 난수로 만든다. 이미 있으면 덮어쓰지 않는다.
#   ./generate-secrets.sh <도메인> <BTS API 주소> <BTS 서비스 ID> [hCaptcha site key] [hCaptcha secret]
# BTS 서비스 키는 BTS 운영자에게 받은 값을 deploy/.env의 BTS_SERVICE_KEY에 직접 넣는다(명령 기록에 남지 않게).
# 필요한 도구: openssl (Linux 기본, Windows는 Git Bash)
set -eu
cd "$(dirname "$0")"
if [ -e .env ]; then echo "deploy/.env가 이미 있습니다. 덮어쓰지 않습니다." >&2; exit 1; fi
if [ $# -lt 3 ]; then echo "사용법: $0 <도메인> <BTS API 주소> <BTS 서비스 ID> [hCaptcha site key] [hCaptcha secret]" >&2; exit 1; fi

rand() { openssl rand -hex 32; }

umask 077
cat > .env <<ENV
SERVER_NAME=$1
HTTP_PORT=80
HTTPS_PORT=443
DEMO_DB_PASSWORD=$(rand)
DEMO_DB_ROOT_PASSWORD=$(rand)
REDIS_PASSWORD=$(rand)
BTS_BASE_URL=$2
BTS_SERVICE_ID=$3
BTS_SERVICE_KEY=
TICKET_SECRET_KEY=$(openssl rand -base64 32)
GATE_API_KEY=$(rand)
CAPTCHA_MODE=hcaptcha
HCAPTCHA_SITE_KEY=${4:-}
HCAPTCHA_SECRET=${5:-}
ENV
echo "deploy/.env를 만들었습니다 (권한 600)."
echo "BTS 운영자에게 받은 서비스 키를 deploy/.env의 BTS_SERVICE_KEY에 넣어야 기동됩니다." >&2
if [ -z "${4:-}" ]; then echo "HCAPTCHA_SITE_KEY, HCAPTCHA_SECRET을 deploy/.env에 채워야 기동됩니다." >&2; fi
