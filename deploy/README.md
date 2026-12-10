# Demo 티켓팅 배포

시연용 Demo 티켓팅 사이트를 한 서버에 Docker Compose로 띄우는 구성입니다.
Demo는 BTS의 고객사(티켓팅 서비스) 중 하나로, 별도 서버의 BTS API를 HTTPS와 서비스 키로 호출합니다.
BTS·AI·관리자 화면은 이 구성에 들어가지 않습니다. [ticket-fds-admin `deploy/`](https://github.com/CD-BTS/ticket-fds-admin/tree/dev/deploy)로 따로 배포합니다.

```
인터넷 ──443/80──▶ web (nginx: Demo 프론트 + /api 프록시, TLS)
                     │ X-Forwarded-For = 실제 접속 주소
                     ▼
                 demo-backend ──▶ demo-mysql, demo-redis (내부망)
                     │
                     ├──▶ https://api.<BTS 도메인>  (BTS 서버, X-API-Key)
                     └──▶ hCaptcha 검증 API
```

| 망 | 컨테이너 | 외부 통신 |
|---|---|---|
| `edge` | web, demo-backend | 가능 (demo-backend → BTS API, hCaptcha) |
| `internal` | demo-backend, MySQL, Redis | **불가** (`internal: true`) |

- 외부에 열리는 포트는 web의 80/443뿐입니다. DB와 Redis는 포트를 게시하지 않습니다.
- 서비스 키는 demo-backend에만 있습니다. 브라우저는 BTS를 직접 호출하지 않습니다.

## 준비

- 서버: Ubuntu 24.04, vCPU 2개·RAM 4GB 이상(스왑 권장). Docker Engine, Docker Compose v2 (`curl -fsSL https://get.docker.com | sh`)
- 이 저장소만 체크아웃하면 됩니다.
- 도메인과 TLS 인증서. 검표용 기기 키(WebCrypto)는 HTTPS에서만 동작하므로 HTTP만으로는 운영할 수 없습니다.
- hCaptcha site key와 secret (https://dashboard.hcaptcha.com). 아래 "CAPTCHA 설정"을 참고합니다. 키가 아직 없으면 `mock`으로 먼저 띄우고 나중에 바꿀 수 있습니다.
- **BTS 연동 정보:** BTS 운영자에게 BTS API 주소(`https://api.<BTS 도메인>`), 서비스 ID, 서비스 키를 받습니다.
  BTS 운영자는 `ticket-fds-admin/deploy/service-key.sh issue <서비스ID>`로 키를 발급합니다.
  BTS 방화벽이 443을 고객사 IP로 제한한다면 이 서버의 공인 IP를 BTS 운영자에게 알려 줍니다.
- 방화벽: 22(운영자 IP), 80·443(전체). 클라우드 콘솔의 방화벽 기능을 씁니다(Docker가 게시한 포트는 서버 안의 ufw를 거치지 않음). Dual-stack 서버라면 IPv6 방화벽에도 80·443을 엽니다.
- **AWS Lightsail(현재 운영 서버):** ticket-fds-admin `deploy/README.md`의 "AWS Lightsail 예"와 같습니다. SSH 사용자는 `ubuntu`이고, `certbot`·`docker`·`./generate-secrets.sh`는 `sudo`로 실행합니다. Static IP, IPv4·IPv6 방화벽(80·443), 스왑 4GB, 자동 스냅샷을 설정합니다.

## 배포 절차

BTS를 먼저 띄웁니다. Demo는 기동 직후 BTS에 공연을 동기화하고, 실패한 공연은 30초마다 다시 보냅니다(`BTS_CONCERT_SYNC_RETRY_MS`).

1. **비밀값 생성:** `deploy/.env`를 새 난수로 만듭니다. 이미 있으면 덮어쓰지 않습니다.
   ```sh
   cd deploy
   ./generate-secrets.sh ticket.example.com https://api.example.com demo-ticketing <hCaptcha site key> <hCaptcha secret>
   ```
   그다음 BTS 운영자에게 받은 서비스 키를 `deploy/.env`의 `BTS_SERVICE_KEY=`에 직접 넣습니다(명령 기록에 남지 않게).
   hCaptcha 키 없이 먼저 띄우려면 키 인자를 빼고, `.env`의 `CAPTCHA_MODE`를 `mock`으로 바꿉니다.
2. **인증서 배치:** `deploy/certs/fullchain.pem`, `deploy/certs/privkey.pem`. `certs/`는 커밋되지 않습니다.
   - Let's Encrypt 예: 80 포트가 비어 있을 때 `certbot certonly --standalone -d ticket.example.com`으로 받은 뒤 위 경로로 복사합니다.
   - **자동 갱신:** ticket-fds-admin `deploy/README.md` "운영"의 갱신 훅을 그대로 쓰되, 멈추고 다시 띄울 서비스를 `proxy` 대신 `web`으로, `D`를 이 `deploy/` 경로로, `NAME`을 `ticket.example.com`으로 바꿉니다. standalone 갱신은 80 포트가 필요하므로 갱신하는 동안(1분 안팎) 사이트가 응답하지 않습니다.
3. **기동:**
   ```sh
   docker compose up -d --build
   docker compose ps
   ```
   처음에는 이미지 빌드(Gradle, npm)와 DB 초기화로 몇 분 걸립니다.
4. **확인:**
   ```sh
   curl -s https://ticket.example.com/api/v1/concerts       # 공연 목록
   docker compose logs demo-backend | grep -i "bts"         # 공연 동기화·Outbox 전송 오류 여부
   ```
   BTS 관리자 화면의 공연 목록에 seed 공연(c1~c3)이 보이면 연동된 것입니다.
   - `Concert sync to BTS failed` 로그가 한두 번 있는 것은 괜찮습니다. BTS가 막 기동한 직후에는 첫 요청이 Demo의 제한 시간(3초)을 넘길 수 있고, 30초 뒤 다시 보냅니다.
   - `BTS_NETWORK`가 계속되면 BTS 주소, 방화벽(이 서버 IP 허용 여부), 인증서를 확인합니다. `401`이면 서비스 키, `403`이면 서비스 ID가 틀린 것입니다.

업데이트: `git pull` 후 `docker compose up -d --build`. DB 구조가 바뀌었다면 아래 "기존 DB 마이그레이션"을 먼저 적용합니다.

## 설정과 비밀값

`deploy/.env`의 항목입니다. 모두 서버에만 두고 저장소에 커밋하지 않습니다(`.gitignore`).

| 변수 | 용도 |
|---|---|
| `SERVER_NAME` | 공개 도메인. nginx `server_name` |
| `HTTP_PORT`, `HTTPS_PORT` | 공개 포트 (기본 80, 443) |
| `DEMO_DB_PASSWORD`, `DEMO_DB_ROOT_PASSWORD` | Demo MySQL |
| `REDIS_PASSWORD` | Demo 대기열 Redis |
| `BTS_BASE_URL` | BTS API 주소. https만 받습니다 |
| `BTS_SERVICE_ID` | BTS에 등록된 서비스 ID |
| `BTS_SERVICE_KEY` | BTS 서비스 키 원문. 이 서버에만 둡니다 |
| `TICKET_SECRET_KEY` | Base64 32바이트. 저장된 TOTP 비밀키 암호화 |
| `GATE_API_KEY` | 검표 담당자 키. `https://<도메인>/gate` 화면에 입력합니다. 확인: `sudo sed -n 's/^GATE_API_KEY=//p' .env` |
| `CAPTCHA_MODE` | `hcaptcha`(운영. 키가 비어 있으면 Demo가 기동하지 않음) 또는 `mock`(산술 문제, 키 없이 시연) |
| `HCAPTCHA_SITE_KEY`, `HCAPTCHA_SECRET` | hCaptcha 키 |

compose가 고정으로 넣는 값:
- `POLICY_DECISION_MODE=bts`: BTS 정책(CAPTCHA·DELAY·차단)이 대기열 입장과 좌석 선점에 적용됩니다.
  `CAPTCHA_MODE=disabled`와 함께 쓰면 CAPTCHA를 요구받은 사용자가 대기열에 들어갈 수 없으므로 compose 기본값을 `hcaptcha`로 둡니다.
- `TRUSTED_PROXIES=172.30.0.10`: web 컨테이너 주소입니다. 이 주소에서 온 요청만 `X-Forwarded-For`를 씁니다(#64).
  web 앞에 로드밸런서를 하나 더 두면, nginx가 그 로드밸런서 주소를 클라이언트로 보게 됩니다.
  이때는 nginx `real_ip` 설정(`set_real_ip_from <LB 대역>`)을 추가해야 사용자별 IP가 기록됩니다.

**서비스 키 교체:** BTS 운영자가 새 키를 발급하면(이전 키도 함께 동작) `.env`의 `BTS_SERVICE_KEY`를 바꾸고
`docker compose up -d demo-backend`로 다시 띄운 뒤, BTS 운영자에게 교체 완료를 알립니다(이전 키 회수).

## CAPTCHA 설정

**hCaptcha 키 발급:**
1. https://dashboard.hcaptcha.com 에 가입합니다(무료 플랜). 첫 사이트 키는 자동으로 만들어집니다.
2. **Generate Secret**으로 secret을 만듭니다. 이때 한 번만 보이므로 바로 안전한 곳에 옮깁니다.
3. Sites에서 사이트를 열고 Hostnames(Domain allowlisting)에 Demo 도메인을 추가해 저장합니다. 허용 목록을 켜면 다른 도메인에서는 이 사이트 키를 쓸 수 없습니다.

**`mock` → `hcaptcha` 전환:** 사이트 키는 demo-backend가 CAPTCHA 요청 응답으로 브라우저에 내려 주므로 다시 빌드하지 않습니다.
```sh
sudo nano .env     # CAPTCHA_MODE=hcaptcha, HCAPTCHA_SITE_KEY=..., HCAPTCHA_SECRET=...
sudo docker compose up -d demo-backend   # 다시 뜨는 동안(30초 안팎) 예매 요청이 실패합니다
```
secret이 맞는지는 서버에서 확인합니다. 응답의 `error-codes`가 `invalid-input-response`(가짜 응답만 거부)면 secret이 맞고, `invalid-input-secret`이면 틀린 것입니다.
```sh
curl -s https://api.hcaptcha.com/siteverify -d "secret=<secret>" -d "response=dummy" -d "sitekey=<site key>"
```

**CAPTCHA가 보이는 사용자:** 모든 사용자가 아니라 BTS 정책이 `REQUIRE_CAPTCHA`(Credit 40 미만 또는 이상 점수 0.5 이상)나 `DELAY`인 사용자에게만 예매 시작 시 "보안 확인" 화면이 나옵니다. 신규 사용자는 Credit 50이라 바로 입장합니다.
- 시연용 의심 계정: 계정 4개가 같은 결제 식별자(예: `test-pay-shared-02`)로 1장씩 예매하면 카드 공유 감점(15점)으로 Credit이 35가 됩니다. BTS의 AI 평가는 1분 주기라 1~2분 뒤에 반영되고, 앞서 평가된 계정은 새 행동(예매 시도 등)이 있어야 다시 평가됩니다.
- 같은 공연에 대기열 입장한 지 5분(`QUEUE_ADMIT_TTL`)이 지나지 않았으면 기존 입장이 그대로 쓰여 CAPTCHA 없이 좌석 화면으로 갑니다. 시연할 때는 그 계정으로 최근에 들어가지 않은 공연을 씁니다.

## 기존 DB 마이그레이션

새 볼륨은 compose가 schema와 필요한 SQL을 자동으로 적용합니다. **이미 데이터가 있는 DB**를 이어 쓸 때만 아래 파일을 번호 순서대로 한 번씩 적용합니다.
각 파일은 반복 실행용이 아닙니다. 적용 전에 백업합니다.

| 파일 (`backend/db/`, 순서대로) | 비고 |
|---|---|
| `04-booking-attempts.sql` | |
| `05-ticket-device-binding.sql`, `07-checkin-challenges.sql` | 검표 |
| `06-event-time-millis.sql` | 02·04 적용 DB. 밀리초 시각 |
| `08-fix-seed-encoding.sql` | seed 한글이 깨진 DB에만 |
| `09-policy-application-outbox.sql` | 정책 적용 기록 |

적용 예:
```sh
docker compose exec -T demo-mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot' < ../backend/db/09-policy-application-outbox.sql
```

이전 통합 구성(Demo·BTS를 한 compose로 띄우던 구성)에서 옮겨 올 때는 BTS DB를 BTS 서버로 옮기고
ticket-fds-admin `deploy/README.md`의 "기존 DB 옮기기"를 따릅니다. Demo의 `.env`에는 위 BTS 연동 값 3개를 새로 넣습니다.

## 백업

```sh
docker compose exec -T demo-mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysqldump -uroot --single-transaction demo_ticketing_db' > demo-$(date +%F).sql
```

Redis에는 대기열 상태만 있습니다(appendonly). 잃어도 사용자가 다시 대기열에 들어오면 됩니다.

## 알려진 한계

- 한 서버 구성입니다. DB 이중화나 무중단 배포는 없습니다.
- seed 공연(c1~c3)이 함께 들어갑니다. 시연용 데이터입니다.
- 카드 등록 화면은 백엔드 API가 없어 브라우저 mock으로 동작합니다(`VITE_USE_MOCK_CARDS=true`).
- BTS가 요청 제한(429)을 알리면 이벤트는 시도 횟수에 넣지 않고 `Retry-After`만큼 기다렸다 다시 보냅니다. 정책 결정이 429를 받으면 아래 장애와 같이 처리합니다.
- BTS가 응답하지 않는 동안 대기열 입장은 503으로 거절되고, 좌석 선점은 허용됩니다. 이벤트는 Outbox에서 약 4분 동안 재전송하다 FAILED가 됩니다([docs/bts-integration.md](../docs/bts-integration.md)). BTS 재기동(1분 안팎)은 재전송으로 이어지지만, 더 긴 중단은 이벤트 누락으로 남습니다.
- CI가 없습니다. 배포 전에 테스트를 실행합니다.
