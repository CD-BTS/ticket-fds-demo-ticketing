# #18 k6 대기열 부하 테스트

최종 발표용 측정 자료를 노트북 한 대에서 얻기 위한 최소 실행기입니다. 운영 코드는 수정하지 않으며, 조건 차이는 환경변수뿐입니다.

| 파일 | 역할 |
|---|---|
| `run.py` | 실행기. e2e 컨테이너 확인 → fixture 초기화 → Demo 서버(`java -jar`) → k6 → DB·Redis 검증 → 그래프 |
| `queue-journey.js` | k6 여정. CAPTCHA(의심 사용자) → 대기열 등록 → 폴링 → 선점 → 확정 → 이탈 |
| `plot.py` | 결과 CSV·표·PNG 생성 (matplotlib) |
| `resources.py` | 호스트·JVM·k6·Docker 자원 표본과 메모리 보호 (기존 #18 하네스에서 가져옴) |

## 준비

- Docker Desktop 실행, JDK 17, Python 3.11+, k6, `pip install matplotlib`
- S3만: `ticket-fds-admin`이 이 저장소와 같은 상위 폴더에 있어야 합니다 (`--admin-repo`로 변경 가능).
- 실행 전 Chrome·IDE 등을 닫아 **가용 RAM 2GiB 이상**을 확보합니다. 미달이면 실행기가 시작하지 않습니다.

## 실행 (PowerShell, 저장소 루트)

```powershell
# 10 VU 사전 점검: S1 두 패턴 + S2 + S3가 끝까지 도는지 확인 (수치는 성능 자료로 쓰지 않음)
python perf/run.py pilot
python perf/run.py pilot --skip-bts        # BTS 없이

# S1 차등 대기열 (mock 정책·mock CAPTCHA, 정상 70% / DELAY 30%, 정원 10)
python perf/run.py s1 --vus 100            # 동시 진입 + DELAY 선진입 두 패턴
python perf/run.py s1 --vus 200
python perf/run.py s1 --vus 500 --pattern simul    # 자원이 충분할 때만

# S2 대기열 유입 제어 적용 전후 (정원 100000 vs 50, 200 VU)
python perf/run.py s2 --vus 200 --repeats 2

# S3 BTS 연동 전후 (AI 제외, 100 VU)
python perf/run.py s3 --vus 100 --repeats 2

# 저장된 결과로 그래프만 다시 생성 (--out을 주면 원본 폴더를 덮어쓰지 않는다)
python perf/plot.py perf/results/<결과 디렉터리>
python perf/plot.py perf/results/<결과 디렉터리> --out <출력 디렉터리>

# 발표용 그래프 (200 VU 결과 → perf/results/presentation, 원본은 읽기만 한다)
python perf/plot_slides.py
```

최종 결과 정리는 [REPORT.md](REPORT.md)에, 공유용 그래프와 집계 CSV는 `perf/artifacts/`에 있습니다 (`perf/results/`의 원본은 Git 제외). 반복 실행의 집계값은 표·CSV·그래프 모두 산술평균입니다.

첫 실행은 `gradlew --stop` 후 `bootJar --no-daemon`으로 빌드합니다. 이후에는 `--skip-build`로 생략할 수 있습니다.

## 환경과 데이터 보호

- `e2e/compose.yaml`의 `cdbts-e2e` 컨테이너(Demo MySQL 3318, Redis 6390, S3만 BTS MySQL 3317)를 씁니다. 필요한 컨테이너만 띄우고, 이미 떠 있으면 그대로 씁니다.
- **컨테이너를 삭제하지 않습니다.** 정리는 직접 `e2e/Stop-E2E.ps1`로 합니다.
- Dev(3308/6380)와 Showcase(3327/3328/6391)에는 접속하지 않습니다.
- 조건마다 시작 전에 이 실행기가 만든 fixture(`k18-*` 공연, `k18_*` 사용자, `perf:k18:*` Redis 키)만 지우고 새 공연·좌석·사용자·키 접두사를 만듭니다. seed 공연과 다른 E2E 시나리오 데이터는 건드리지 않습니다.
- S3 ON 조건은 e2e BTS DB에 사용자·이벤트·정책 결정 행을 남깁니다 (일회성 tmpfs DB).
- Demo·BTS 서버는 실행기 전용 임의 포트로 띄우므로 `Start-E2E.ps1`로 띄운 서버(18080/18081)와 충돌하지 않습니다.
- AI 서버와 프론트엔드는 실행하지 않습니다 (`AI_ENABLED=false`).

## 시나리오

### S1 차등 대기열

VU 1개가 고유 사용자 1명이고 여정은 1회입니다. 입장 후 3초 체류한 뒤 `leave`를 호출합니다 (서버는 입장 자리를 자동 반환하지 않습니다).

| 패턴 | 도착 방식 |
|---|---|
| `simul` | 모든 사용자가 0~10초 사이에 섞여서 도착 |
| `delay-first` | DELAY 사용자가 0~2초에 먼저 도착, 정상 사용자는 3초부터 초당 5명씩 지속 유입 |

`delay-first`에서 정상 유입률이 처리율(정원 ÷ 체류 시간)보다 높으면 일반 대기열이 길어지고, 후순위 사용자의 표시 순번(일반 대기자 수 + 후순위 내 순위)이 증가합니다. 증가 여부는 `group-wait.csv`의 `usersWithPositionRise`, `maxPositionRise`에 관측값 그대로 기록됩니다. 도착 계획은 `--seed`로 고정되며 결과를 사후에 보정하지 않습니다.

### S2 대기열 유입 제어 적용 전후

같은 사용자 수·도착 계획·좌석 수·여정(VU당 3회 예매)에서 `QUEUE_CAPACITY`만 100000과 50으로 바꿉니다. **양쪽 모두 Redis 대기열 API를 호출하므로 "Redis 적용 전후"가 아니라 "대기열 유입 제어 적용 전후" 비교입니다.**

### S3 BTS 연동 전후 (AI 제외)

| | OFF | ON |
|---|---|---|
| `POLICY_DECISION_MODE` | `disabled` (전원 ALLOW) | `bts` |
| `BTS_ENABLED` | `false` | `true` |
| 대기열 등록 | BTS 호출 없음 | 사용자 등록(첫 1회) + 정책 결정 `QUEUE_JOIN` |
| 좌석 선점 | BTS 호출 없음 | 정책 결정 `BOOKING_ATTEMPT` |
| Outbox | 저장만 (PENDING) | 5초 주기로 BTS에 전송 (SENT) |

신규 사용자는 BTS에서 ALLOW를 받습니다. 실제로 받은 조치는 `btsPolicyDecisions`에 기록되므로 ALLOW가 아닌 결정이 섞였는지 확인할 수 있습니다. **AI 추론을 포함한 BTS 전체 성능이 아니라 AI를 제외한 연동 오버헤드입니다.**

## 대기 시간 계산

대기 시간은 응답의 `expiresAt`에서 TTL을 빼서 Redis 시계 기준으로 구합니다.

- WAITING의 `expiresAt` = 등록 시각 + 대기 TTL(30분)
- ADMITTED의 `expiresAt` = 입장 시각 + 입장 TTL(5분)
- 대기 시간 = (입장 `expiresAt` − 5분) − (등록 `expiresAt` − 30분)

`queue.lua`에서 두 값은 각각 등록 시와 승격 시 한 번만 기록됩니다. 상태 조회, 중복 등록, 좌석 선점의 입장 검사는 값을 갱신하지 않으므로 계산이 왜곡되지 않습니다. 주의할 점은 두 가지입니다.

- 승격은 누군가의 대기열 호출(Lua 실행) 때 일어납니다. 입장 시각은 자리가 빈 시각이 아니라 그 뒤 첫 호출 시각입니다. 폴링이 많을수록 차이는 작아집니다.
- 한 번의 Lua 실행에서 함께 입장한 사용자는 입장 시각이 같습니다. 입장 순서는 그 안에서 등록 순서로 매깁니다.

등록 즉시 입장한 사용자의 대기 시간은 0입니다.

## 결과 파일

`perf/results/<시각>-<시나리오>/` (Git 제외)

| 파일 | 내용 |
|---|---|
| `summary.md` | 전체 표 요약, 미측정 항목 |
| `results.json` | 조건별 지표 원본 |
| `s2-compare.{csv,md,png}`, `s3-compare.{csv,md,png}` | 조건 비교표와 응답 시간 그래프 |
| `<조건>/k6-dashboard.html` | k6 HTML Dashboard |
| `<조건>/k6-summary.json`, `events.jsonl` | k6 요약, 사용자별 이벤트 원본 |
| `<조건>/users.csv`, `positions.csv`, `queue-length.csv` | 사용자별 순서·대기 시간, 순번 시계열, 대기열 길이 표본 |
| `<조건>/group-wait.{csv,md}` | 그룹별 평균/p95 대기 시간 |
| `<조건>/01-position-trajectories.png` | 사용자별 대기 순번 변화 |
| `<조건>/02-arrival-vs-admission.png` | 도착 순서와 입장 순서 |
| `<조건>/03-queue-length.png` | 일반/후순위 대기열 길이 |
| `<조건>/04-wait-by-group.png` | 그룹별 대기 시간 |
| `<조건>/resources.jsonl`, `db.json`, `environment.json` | 자원 표본, DB·Redis·Outbox 검증, 실행 설정 |

실행 중에는 콘솔에 출력되는 `http://127.0.0.1:<포트>`에서 실시간 대시보드를 볼 수 있습니다. 세션 토큰이 든 k6 입력 파일은 실행 후 삭제합니다.

## 측정 한계

- 서버·DB·Redis·k6가 한 노트북에서 CPU와 메모리를 나눠 씁니다. 절대 TPS와 응답 시간은 서버 성능 수치가 아니며, 같은 조건에서의 상대 비교만 유효합니다.
- 보호 조건(기존 #18과 동일): 시작 전 가용 RAM 2GiB 미만이면 시작하지 않습니다. 실행 중 가용 768MiB 미만 3회 연속, 가용 1GiB 미만에서 지속 페이징, k6 CPU 80% 초과 5회 연속이면 중단합니다. 중단된 조건은 `summary.md`에 미측정으로 남습니다.
- 메모리가 부족하면 조건을 낮추지 말고 VU를 줄이거나 500 VU를 생략합니다.
- JVM 힙 512MiB, Hikari 10, Tomcat 스레드 200입니다. 모든 요청은 loopback이라 네트워크 지연이 없습니다.
- S1의 입장 순서와 Redis 시계 기준 대기 시간은 자원 경합의 영향을 덜 받습니다. 순번 궤적의 시간축은 k6 시계이며 폴링 간격(1초)만큼의 해상도입니다.
