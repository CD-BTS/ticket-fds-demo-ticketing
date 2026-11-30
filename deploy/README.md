# 통합 배포 (#65)

Demo 티켓팅, BTS(ticket-fds-admin), AI(ticket-fds-ai)를 한 서버에 Docker Compose로 띄우는 구성입니다.

```
인터넷 ──443/80──▶ web (nginx: Demo 프론트 + /api 프록시, TLS)
                     │ X-Forwarded-For = 실제 접속 주소
                     ▼
                 demo-backend ──▶ demo-mysql, demo-redis
                     │ http://bts:8080 (내부망)        └─ hCaptcha 검증 API(외부)
                     ▼
                    bts ──▶ bts-mysql
                     │ http://ai:8000
                     ▼
                     ai
서버 127.0.0.1:8088 ──▶ admin-web (관리자 화면 + /api → bts)
```

| 망 | 컨테이너 | 외부 통신 |
|---|---|---|
| `edge` | web, demo-backend | 가능 (demo-backend → hCaptcha) |
| `internal` | demo-backend, bts, ai, MySQL 2개, Redis, admin-web | **불가** (`internal: true`) |
| `admin` | admin-web | 127.0.0.1 포트 게시용 |

- 외부에 열리는 포트는 web의 80/443뿐입니다. BTS, AI, DB, Redis는 포트를 게시하지 않습니다.
- AI 서버에는 인증이 없으므로 내부망에서 BTS만 호출합니다.
- 관리자 화면은 서버의 `127.0.0.1:${ADMIN_PORT}`에만 열립니다. 서버 밖에서는 SSH 터널로 접속합니다.

## 준비

- Docker Engine, Docker Compose v2
- 세 저장소를 같은 상위 폴더에 체크아웃합니다. 다른 위치라면 `deploy/.env`의 `ADMIN_REPO`, `AI_REPO`를 바꿉니다.
  ```
  CD-BTS/
    ticket-fds-demo-ticketing/   ← 이 저장소 (deploy/에서 실행)
    ticket-fds-admin/
    ticket-fds-ai/
  ```
  - ticket-fds-admin은 `backend/Dockerfile`, `frontend/Dockerfile`이 있는 버전(ticket-fds-admin #65 이후)이어야 합니다.
  - ticket-fds-ai는 최종 모델(`fds-if-v4.0.0`)이 들어간 `dev` 이후 버전이어야 합니다. 이전 Dockerfile은 없는 `train_model.py`를 참조해 빌드가 실패합니다.
- 도메인과 TLS 인증서. 검표용 기기 키(WebCrypto)는 HTTPS에서만 동작하므로 HTTP만으로는 운영할 수 없습니다.
- hCaptcha site key와 secret (https://dashboard.hcaptcha.com). 사이트 설정에 도메인을 등록합니다.

## 배포 절차

1. **비밀값 생성:** `deploy/.env`를 새 난수로 만듭니다. 이미 있으면 덮어쓰지 않습니다.
   ```sh
   cd deploy
   ./generate-secrets.sh ticket.example.com <hCaptcha site key> <hCaptcha secret>
   ```
   **관리자 키 원문은 이때 한 번만 출력됩니다.** 파일에는 해시만 저장되므로 출력된 키를 안전한 곳에 보관합니다.
   잃어버리면 새 키를 만들어 `BTS_ADMIN_KEY_SHA256`을 바꾸고 `docker compose up -d bts`로 다시 띄웁니다.
   `BTS_PSEUDONYM_KEY`도 이때 만들어집니다. 이 값은 DB와 함께 백업하고 바꾸지 않습니다.
2. **인증서 배치:** `deploy/certs/fullchain.pem`, `deploy/certs/privkey.pem`. `certs/`는 커밋되지 않습니다.
   - Let's Encrypt 예: 80 포트가 비어 있을 때 `certbot certonly --standalone -d ticket.example.com`으로 받은 뒤 위 경로로 복사합니다.
     인증서를 갱신하면 `docker compose exec web nginx -s reload`를 실행합니다.
3. **기동:**
   ```sh
   docker compose up -d --build
   docker compose ps
   ```
   처음에는 이미지 빌드(Gradle, npm, AI 모델 학습)와 DB 초기화로 몇 분 걸립니다.
4. **확인:**
   ```sh
   curl -s https://ticket.example.com/api/v1/concerts       # 공연 목록
   docker compose logs demo-backend | grep -i "bts"         # 공연 동기화·Outbox 전송 오류 여부
   ```
5. **관리자 화면:** 로컬 PC에서 `ssh -L 8088:127.0.0.1:8088 <서버>` 후 브라우저에서 `http://localhost:8088`. 1단계의 관리자 키로 로그인합니다.

업데이트: 각 저장소를 `git pull`한 뒤 `docker compose up -d --build`. DB 구조가 바뀌었다면 아래 "기존 DB 마이그레이션"을 먼저 적용합니다.

## 설정과 비밀값

`deploy/.env`의 항목입니다. 모두 서버에만 두고 저장소에 커밋하지 않습니다(`.gitignore`).

| 변수 | 용도 |
|---|---|
| `SERVER_NAME` | 공개 도메인. nginx `server_name` |
| `HTTP_PORT`, `HTTPS_PORT` | 공개 포트 (기본 80, 443) |
| `ADMIN_PORT` | 관리자 화면 포트, 127.0.0.1에만 게시 (기본 8088) |
| `ADMIN_REPO`, `AI_REPO` | 다른 저장소 경로 |
| `DEMO_DB_PASSWORD`, `DEMO_DB_ROOT_PASSWORD` | Demo MySQL |
| `BTS_DB_PASSWORD`, `BTS_DB_ROOT_PASSWORD` | BTS MySQL |
| `REDIS_PASSWORD` | Demo 대기열 Redis |
| `BTS_SERVICE_KEY` | Demo가 BTS를 호출할 때 쓰는 서비스 키 원문 |
| `BTS_SERVICE_KEY_SHA256` | 위 키의 SHA-256. BTS는 해시만 받습니다 |
| `BTS_ADMIN_KEY_SHA256` | 관리자 키의 SHA-256. 원문은 관리자만 보관합니다 |
| `BTS_PSEUDONYM_KEY` | BTS가 결제 식별자·IP를 저장 전에 HMAC 토큰(`ps1:`)으로 바꾸는 키. Base64 32바이트. **처음 정한 값을 바꾸지 않습니다**(바꾸면 이전 데이터와 일치하지 않아 카드 공유·IP 집계가 끊김). DB와 함께 백업합니다 |
| `BTS_PSEUDONYM_BACKFILL` | 기본 `false`. 가명화 이전 데이터가 있는 BTS DB를 이어 쓸 때만 한 번 `true` (아래 마이그레이션) |
| `TICKET_SECRET_KEY` | Base64 32바이트. 저장된 TOTP 비밀키 암호화 |
| `GATE_API_KEY` | 검표 담당자 키 (`/gate` 화면) |
| `CAPTCHA_MODE` | `hcaptcha`(운영). 키가 비어 있으면 Demo가 기동하지 않습니다 |
| `HCAPTCHA_SITE_KEY`, `HCAPTCHA_SECRET` | hCaptcha 키 |

compose가 고정으로 넣는 값:
- `POLICY_DECISION_MODE=bts`: BTS 정책(CAPTCHA·DELAY·차단)이 대기열 입장과 좌석 선점에 적용됩니다.
  `CAPTCHA_MODE=disabled`와 함께 쓰면 CAPTCHA를 요구받은 사용자가 대기열에 들어갈 수 없으므로 compose 기본값을 `hcaptcha`로 둡니다.
- `AI_ENABLED=true`: BTS가 1분마다 AI 평가를 반영합니다.
- `TRUSTED_PROXIES=172.30.0.10`: web 컨테이너 주소입니다. 이 주소에서 온 요청만 `X-Forwarded-For`를 씁니다(#64).
  web 앞에 로드밸런서를 하나 더 두면, nginx가 그 로드밸런서 주소를 클라이언트로 보게 됩니다.
  이때는 nginx `real_ip` 설정(`set_real_ip_from <LB 대역>`)을 추가해야 사용자별 IP가 기록됩니다.
- `BTS_BASE_URL=http://bts:8080`, `BTS_ALLOW_INSECURE_HOSTS=bts`: 같은 서버의 내부망이라 http로 호출합니다.
  Demo는 루프백이 아닌 주소에 https만 허용하는데, 이 호스트 이름만 예외로 둡니다. BTS를 다른 서버에 두면 https 주소를 쓰고 이 값을 비웁니다.

## 기존 DB 마이그레이션

새 볼륨은 compose가 schema와 필요한 SQL을 자동으로 적용합니다. **이미 데이터가 있는 DB**를 이어 쓸 때만 아래 파일을 번호 순서대로 한 번씩 적용합니다.
각 파일은 반복 실행용이 아닙니다. 적용 전에 백업합니다.

| DB | 파일 (순서대로) | 비고 |
|---|---|---|
| Demo `demo_ticketing_db` | `backend/db/04-booking-attempts.sql` | |
| | `05-ticket-device-binding.sql`, `07-checkin-challenges.sql` | 검표 |
| | `06-event-time-millis.sql` | 02·04 적용 DB. 밀리초 시각 |
| | `08-fix-seed-encoding.sql` | seed 한글이 깨진 DB에만 |
| | `09-policy-application-outbox.sql` | 정책 적용 기록 |
| BTS `fairticket_db` | `ticket-fds-admin/backend/db/manual/038`, `040`, `056`, `062`, `063`, `067` | 각 파일 머리말의 조건 확인 |

적용 예:
```sh
docker compose exec -T demo-mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysql -uroot' < ../backend/db/09-policy-application-outbox.sql
```

**BTS 가명화 이전 데이터:** 기존 BTS DB에는 결제 식별자·IP가 원문으로 남아 있습니다. 위 SQL을 적용한 뒤 한 번 변환합니다.
```sh
BTS_PSEUDONYM_BACKFILL=true docker compose up -d bts
docker compose logs -f bts | grep -m1 "Pseudonym backfill finished"   # 이벤트 수·user_card 이동 수가 출력됨
docker compose up -d bts                                               # 기본값(false)으로 다시 기동
```
변환은 반복 실행해도 결과가 같습니다. 변환 전 백업에는 원문이 남아 있으므로 백업 보관 기간을 정해 둡니다.

BTS 기존 DB를 옮겨 올 때는 시각이 UTC로 저장돼 있는지 확인합니다. 이전 개발용 compose는 MySQL을 `TZ=Asia/Seoul`로 띄웠습니다.
확인 SQL은 ticket-fds-admin #49 PR 본문에 있습니다. 이 구성의 MySQL은 모두 UTC입니다.

## 백업

```sh
docker compose exec -T demo-mysql sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysqldump -uroot --single-transaction demo_ticketing_db' > demo-$(date +%F).sql
docker compose exec -T bts-mysql  sh -c 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" mysqldump -uroot --single-transaction fairticket_db'     > bts-$(date +%F).sql
```

Redis에는 대기열 상태만 있습니다(appendonly). 잃어도 사용자가 다시 대기열에 들어오면 됩니다.

## 알려진 한계

- 한 서버에 모두 띄우는 구성입니다. DB 이중화나 무중단 배포는 없습니다.
- seed 공연(c1~c3)이 함께 들어갑니다. 시연용 데이터입니다.
- 카드 등록 화면은 백엔드 API가 없어 브라우저 mock으로 동작합니다(`VITE_USE_MOCK_CARDS=true`).
- 서비스 키 교체: BTS는 서비스마다 키 해시를 2개까지 받지만(ticket-fds-admin), 이 compose는 `BTS_SERVICE_KEY_SHA256` 하나만 넘깁니다. 교체할 때는 `compose.yaml`의 `BTS_API_KEY_HASHES`를 `{"demo-ticketing":["<새 해시>","<이전 해시>"]}`로 바꿔 BTS를 다시 띄우고, Demo의 `BTS_SERVICE_KEY`를 바꾼 뒤 이전 해시를 지웁니다.
- 세 저장소 모두 CI가 없습니다. 배포 전에 각 저장소에서 테스트를 실행합니다.
