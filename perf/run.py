"""#18 k6 대기열 부하 테스트 실행기. Windows + Python 표준 라이브러리만 사용한다.

기존 E2E 환경(e2e/compose.yaml의 cdbts-e2e 컨테이너)을 재사용하고 Demo 서버는 bootJar를 java -jar로 띄운다.
Dev(3308/6380)·Showcase(3327/3328/6391) 데이터에는 접속하지 않는다. 컨테이너를 삭제하지 않는다.
운영 코드는 수정하지 않으며 조건 차이는 환경변수뿐이다.
"""
import argparse
import base64
import hashlib
import json
import os
from pathlib import Path
import random
import secrets
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime

from resources import Sampler, Windows, utc

sys.stdout.reconfigure(encoding='utf-8')
sys.stderr.reconfigure(encoding='utf-8')

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
BACKEND = ROOT / 'backend'
COMPOSE = ROOT / 'e2e' / 'compose.yaml'
NO_WINDOW = subprocess.CREATE_NO_WINDOW
MIN_FREE = 2 * 1024**3            # 기존 #18 보호 조건: 시작 전 가용 RAM 2GiB
WAIT_TTL_MS, ADMIT_TTL_MS = 30 * 60 * 1000, 5 * 60 * 1000
PAYMENT = 'test-pay-shared-01'
SERVICE = 'demo-ticketing'
# e2e/compose.yaml의 일회성(tmpfs) 컨테이너. 이름·포트가 이 값일 때만 접속한다.
DEMO_DB = {'service': 'demo-mysql', 'container': 'cdbts-e2e-demo-mysql', 'user': 'demo_e2e', 'password': 'demo-e2e-only',
           'database': 'demo_ticketing_db', 'port': 3318}
BTS_DB = {'service': 'bts-mysql', 'container': 'cdbts-e2e-bts-mysql', 'user': 'bts_e2e', 'password': 'bts-e2e-only',
          'database': 'fairticket_db', 'port': 3317}
REDIS = {'service': 'demo-redis', 'container': 'cdbts-e2e-demo-redis', 'port': 6390}
KEY_ROOT = 'perf:k18'


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding='utf-8')


def read(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def command(args, text=None, cwd=None, check=True):
    result = subprocess.run(args, input=text, capture_output=True, text=True, encoding='utf-8', errors='replace',
                            cwd=cwd, creationflags=NO_WINDOW)
    if check and result.returncode:
        raise RuntimeError(f'{" ".join(args[:3])} 실패: ' + (result.stderr or result.stdout)[-800:])
    return result.stdout.strip()


def free_port():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        return sock.getsockname()[1]


def host_memory():
    windows = Windows()
    try:
        return windows.host()
    finally:
        windows.close()


def preflight():
    host = host_memory()
    print(f'가용 RAM: {host["availableBytes"] / 1024**2:.0f} MiB / 전체 {host["totalBytes"] / 1024**2:.0f} MiB', flush=True)
    if host['availableBytes'] < MIN_FREE:
        raise RuntimeError('시작 전 가용 RAM 2GiB 미달: 다른 프로그램을 직접 정리한 뒤 다시 실행하세요. 테스트를 시작하지 않습니다.')
    return host


class Redis:
    """ZCARD/SCAN/DEL만 쓰는 최소 RESP 클라이언트. e2e Redis(비밀번호 없음, loopback)에만 붙는다."""

    def __init__(self):
        self.sock = socket.create_connection(('127.0.0.1', REDIS['port']), timeout=5)
        self.file = self.sock.makefile('rb')

    def call(self, *args):
        out = b'*%d\r\n' % len(args)
        for arg in args:
            data = str(arg).encode()
            out += b'$%d\r\n%s\r\n' % (len(data), data)
        self.sock.sendall(out)
        return self._read()

    def _read(self):
        line = self.file.readline().rstrip(b'\r\n')
        kind, rest = line[:1], line[1:]
        if kind == b'+':
            return rest.decode()
        if kind == b'-':
            raise RuntimeError('Redis 오류: ' + rest.decode())
        if kind == b':':
            return int(rest)
        if kind == b'$':
            size = int(rest)
            return None if size < 0 else self.file.read(size + 2)[:-2].decode()
        if kind == b'*':
            return [self._read() for _ in range(int(rest))]
        raise RuntimeError('Redis 응답 해석 실패')

    def close(self):
        self.sock.close()


def queue_base(prefix, concert):
    tag = base64.urlsafe_b64encode(concert.encode()).decode().rstrip('=')
    return prefix + ':{' + tag + '}:'


class QueueSampler:
    """1초마다 일반/후순위/입장 ZSET 길이를 기록한다. ZCARD는 Lua를 실행하지 않으므로 승격을 유발하지 않는다."""

    def __init__(self, path, base):
        self.path, self.base = path, base
        self.stop = threading.Event()
        self.thread = threading.Thread(target=self.run, daemon=True)

    def start(self):
        self.thread.start()

    def run(self):
        redis = Redis()
        try:
            with self.path.open('w', encoding='utf-8', newline='') as file:
                file.write('localMs,redisMs,waiting,waitingDelayed,admitted\n')
                while not self.stop.is_set():
                    now = redis.call('TIME')
                    row = [int(time.time() * 1000), int(now[0]) * 1000 + int(now[1]) // 1000,
                           redis.call('ZCARD', self.base + 'waiting'), redis.call('ZCARD', self.base + 'waiting-delayed'),
                           redis.call('ZCARD', self.base + 'admitted')]
                    file.write(','.join(map(str, row)) + '\n'); file.flush()
                    self.stop.wait(1)
        finally:
            redis.close()

    def close(self):
        self.stop.set(); self.thread.join(5)


def sql(target, text):
    return command(['docker', 'exec', '-i', '-e', 'MYSQL_PWD=' + target['password'], target['container'], 'mysql',
                    '-u' + target['user'], target['database'], '--batch', '--raw', '--skip-column-names',
                    '--default-character-set=utf8mb4'], text=text)


def rows(target, text):
    return [line.split('\t') for line in sql(target, text).splitlines() if line]


def healthy(container):
    return command(['docker', 'inspect', '--format', '{{if .State.Health}}{{.State.Health.Status}}{{end}}', container],
                   check=False) == 'healthy'


def ensure_containers(need_bts):
    """필요한 e2e 컨테이너만 띄운다. 이미 떠 있으면 그대로 쓰고, 어떤 경우에도 삭제하지 않는다."""
    if subprocess.run(['docker', 'info'], capture_output=True, creationflags=NO_WINDOW).returncode:
        raise RuntimeError('Docker에 연결할 수 없습니다. Docker Desktop을 먼저 실행하세요.')
    targets = [DEMO_DB, REDIS] + ([BTS_DB] if need_bts else [])
    state = {t['container']: healthy(t['container']) for t in targets}
    missing = [t['service'] for t in targets if not state[t['container']]]
    if missing:
        print('e2e 컨테이너 기동: ' + ', '.join(missing), flush=True)
        env = os.environ.copy()
        env.setdefault('ADMIN_REPO', str(ROOT.parent / 'ticket-fds-admin'))
        result = subprocess.run(['docker', 'compose', '-f', str(COMPOSE), 'up', '-d', '--wait', *missing],
                                capture_output=True, text=True, encoding='utf-8', errors='replace', env=env, creationflags=NO_WINDOW)
        if result.returncode:
            raise RuntimeError('e2e 컨테이너 기동 실패: ' + result.stderr[-800:])
    return {'preexisting': [name for name, ok in state.items() if ok], 'startedByRunner': missing}


def build_jar(backend, skip):
    libs = backend / 'build' / 'libs'
    if not skip:
        print(f'빌드: {backend}', flush=True)
        subprocess.run(['cmd', '/c', 'gradlew.bat', '--stop'], cwd=backend, capture_output=True, creationflags=NO_WINDOW)
        result = subprocess.run(['cmd', '/c', 'gradlew.bat', 'bootJar', '--no-daemon', '--console=plain'], cwd=backend,
                                capture_output=True, text=True, encoding='utf-8', errors='replace', creationflags=NO_WINDOW)
        if result.returncode:
            raise RuntimeError('bootJar 빌드 실패: ' + (result.stdout + result.stderr)[-1500:])
    jars = sorted((j for j in libs.glob('*.jar') if not j.name.endswith('-plain.jar')), key=lambda j: j.stat().st_mtime)
    if not jars:
        raise RuntimeError(f'실행 JAR가 없습니다: {libs} (--skip-build 없이 실행하세요)')
    return jars[-1]


def purge():
    """이 실행기가 만든 k18 fixture만 e2e Demo DB·Redis에서 지운다. seed·다른 시나리오 데이터는 건드리지 않는다."""
    sql(DEMO_DB, r"""
START TRANSACTION;
CREATE TEMPORARY TABLE k18c AS SELECT id FROM concerts WHERE public_id LIKE 'k18-%';
CREATE TEMPORARY TABLE k18u AS SELECT id FROM demo_users WHERE public_user_id LIKE 'k18\_%';
DELETE FROM booking_attempt_events WHERE attempt_id IN (SELECT attempt_id FROM booking_attempts WHERE concert_id IN (SELECT id FROM k18c));
DELETE FROM booking_attempts WHERE concert_id IN (SELECT id FROM k18c);
DELETE FROM outbox_events WHERE user_id IN (SELECT id FROM k18u);
UPDATE concert_seats SET state='AVAILABLE',active_hold_id=NULL,active_booking_id=NULL WHERE concert_id IN (SELECT id FROM k18c);
DELETE t FROM admission_tickets t JOIN bookings b ON b.id=t.booking_id WHERE b.concert_id IN (SELECT id FROM k18c);
DELETE i FROM booking_seats i JOIN bookings b ON b.id=i.booking_id WHERE b.concert_id IN (SELECT id FROM k18c);
DELETE FROM bookings WHERE concert_id IN (SELECT id FROM k18c);
DELETE i FROM seat_hold_items i JOIN seat_holds h ON h.id=i.hold_id WHERE h.concert_id IN (SELECT id FROM k18c);
DELETE FROM seat_holds WHERE concert_id IN (SELECT id FROM k18c);
DELETE FROM concert_seats WHERE concert_id IN (SELECT id FROM k18c);
DELETE FROM concerts WHERE id IN (SELECT id FROM k18c);
DELETE FROM demo_sessions WHERE user_id IN (SELECT id FROM k18u);
DELETE FROM demo_users WHERE id IN (SELECT id FROM k18u);
COMMIT;
""")
    redis = Redis()
    try:
        cursor, removed = '0', 0
        while True:
            cursor, keys = redis.call('SCAN', cursor, 'MATCH', KEY_ROOT + ':*', 'COUNT', 500)
            if keys:
                removed += redis.call('DEL', *keys)
            if cursor == '0':
                break
    finally:
        redis.close()
    return removed


def api(base, method, path, token=None, body=None, expected=(200, 201)):
    headers = {'Content-Type': 'application/json'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    request = urllib.request.Request(base + '/api/v1' + path, headers=headers, method=method,
                                     data=None if body is None else json.dumps(body).encode())
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            status, content = response.status, response.read()
    except urllib.error.HTTPError as response:
        status, content = response.code, response.read()
    payload = json.loads(content) if content else {}
    if status not in expected:
        raise RuntimeError(f'API 실패: {method} {path}: {status} {payload.get("code")}')
    return payload


def wait_http(url, process, seconds, log):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise RuntimeError(f'서버가 시작 중 종료됐습니다: {log}')
        try:
            urllib.request.urlopen(url, timeout=3).close()
            return
        except urllib.error.HTTPError:
            return      # 401 등 HTTP 응답이 오면 서버는 떠 있다
        except OSError:
            time.sleep(1)
    raise RuntimeError(f'서버 시작 시간 초과: {log}')


def clean_env():
    env = os.environ.copy()
    for key in list(env):
        if key.startswith(('SPRING_', 'DB_', 'REDIS_', 'QUEUE_', 'BTS_', 'POLICY_', 'CAPTCHA_', 'HCAPTCHA_', 'CHECKIN_', 'AI_', 'K6_', 'PERF_')) \
                or key in ('SERVER_PORT', 'TRUSTED_PROXIES', 'TICKET_SECRET_KEY', 'GATE_API_KEY'):
            env.pop(key)
    return env


def plan_users(run, vus, pattern, args):
    """사용자 그룹과 도착 시각. 고정 시드라 같은 인자면 같은 계획이 나온다."""
    rng = random.Random(args.seed)
    if pattern == 'load':
        return [{'n': i + 1, 'id': f'k18_{run}_n_{i + 1:04d}', 'group': 'ALLOW', 'captcha': False,
                 'arrive': round(rng.uniform(0, args.ramp), 3)} for i in range(vus)]
    delayed = round(vus * args.delay_ratio)
    order = list(range(vus)); rng.shuffle(order)
    groups = ['ALLOW'] * vus
    for index in order[:delayed]:
        groups[index] = 'DELAY'
    users, normal = [], 0
    for i, group in enumerate(groups):
        if pattern == 'simul':
            arrive = rng.uniform(0, args.ramp)
        elif group == 'DELAY':
            arrive = rng.uniform(0, args.delay_window)
        else:
            arrive = args.normal_start + normal / args.normal_rate; normal += 1
        users.append({'n': i + 1, 'id': f'k18_{run}_{"s" if group == "DELAY" else "n"}_{i + 1:04d}', 'group': group,
                      'captcha': group == 'DELAY', 'arrive': round(arrive, 3)})
    return users


def metric(summary, name, field='count'):
    return summary.get('metrics', {}).get(name, {}).get('values', {}).get(field)


def resource_summary(path):
    samples = [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line] if path.exists() else []
    measured = [s for s in samples if s.get('phase') == 'measure']

    def pick(role, key, scale=1.0):
        found = [s[role][key] * scale for s in measured if isinstance(s.get(role), dict) and isinstance(s[role].get(key), (int, float))]
        return {'samples': len(found), 'avg': sum(found) / len(found) if found else None, 'max': max(found) if found else None}

    def docker(role):
        found = []
        for s in measured:
            value = (s.get(role) or {}).get('CPUPerc')
            if value:
                found.append(float(value.rstrip('%')))
        return {'samples': len(found), 'avg': sum(found) / len(found) if found else None, 'max': max(found) if found else None}

    free = [s['host']['availableBytes'] / 1024**2 for s in measured]
    return {'samples': len(measured), 'hostAvailableMiBMin': min(free) if free else None,
            'javaCpuPercentHost': pick('java', 'cpuPercentHost'), 'javaRssMiB': pick('java', 'rssBytes', 1 / 1024**2),
            'k6CpuPercentHost': pick('k6', 'cpuPercentHost'), 'k6RssMiB': pick('k6', 'rssBytes', 1 / 1024**2),
            'btsCpuPercentHost': pick('bts', 'cpuPercentHost'), 'btsRssMiB': pick('bts', 'rssBytes', 1 / 1024**2),
            'mysqlCpuPercentOneCore': docker('mysql'), 'redisCpuPercentOneCore': docker('redis'),
            'note': 'java/k6/bts CPU는 호스트 전체 논리 CPU=100%, Docker CPU는 논리 CPU 1개=100%'}


class Bts:
    """S3 ON 조건용 BTS(ticket-fds-admin). AI는 끈다(AI_ENABLED=false). 실행기 전용 포트·키로 띄운다."""

    def __init__(self, admin_repo, folder, skip_build):
        self.jar = build_jar(Path(admin_repo) / 'backend', skip_build)
        self.key = 'perf-svc-' + secrets.token_hex(20)
        self.port = free_port()
        self.url = f'http://127.0.0.1:{self.port}'
        env = clean_env()
        env.update({'DB_URL': f'jdbc:mysql://127.0.0.1:{BTS_DB["port"]}/{BTS_DB["database"]}?useSSL=false&allowPublicKeyRetrieval=true&serverTimezone=Asia/Seoul&characterEncoding=UTF-8',
                    'DB_USERNAME': BTS_DB['user'], 'DB_PASSWORD': BTS_DB['password'], 'JPA_SHOW_SQL': 'false', 'AI_ENABLED': 'false',
                    'BTS_API_KEY_HASHES': json.dumps({SERVICE: hashlib.sha256(self.key.encode()).hexdigest()}, separators=(',', ':')),
                    'BTS_ADMIN_API_KEYS': json.dumps([{'hash': hashlib.sha256(secrets.token_hex(20).encode()).hexdigest(), 'allServices': True, 'services': []}], separators=(',', ':'))})
        self.log_path = folder / 'bts-server.log'
        self.log = self.log_path.open('w', encoding='utf-8')
        self.process = subprocess.Popen(['java', '-Xms128m', '-Xmx384m', '-jar', str(self.jar), '--server.address=127.0.0.1',
                                         f'--server.port={self.port}'], env=env, stdout=self.log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
        try:
            wait_http(self.url + '/api/v1/users', self.process, 240, self.log_path)
        except Exception:
            self.close(); raise
        print(f'BTS 준비: {self.url} (AI 비활성)', flush=True)

    def close(self):
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(20)
            except subprocess.TimeoutExpired:
                self.process.kill()
        self.log.close()


class Condition:
    """한 조건(서버 1회 기동 + k6 1회 실행)."""

    def __init__(self, folder, label, scenario, pattern, vus, capacity, policy, args, jar, containers, bts=None, iterations=1,
                 poll=1.0, dwell=0.0, think=0.0):
        self.folder, self.label, self.scenario, self.pattern = folder, label, scenario, pattern
        self.vus, self.capacity, self.policy, self.args, self.jar, self.bts = vus, capacity, policy, args, jar, bts
        self.iterations, self.poll, self.dwell, self.think = iterations, poll, dwell, think
        self.run = secrets.token_hex(4)
        self.concert = f'k18-{self.run}-{scenario}'
        self.prefix = f'{KEY_ROOT}:{self.run}'
        self.java = self.sampler = self.queue_sampler = self.server_log = None
        self.input_file = folder / 'k6-private-input.json'
        folder.mkdir(parents=True, exist_ok=False)
        self.meta = {'run': self.run, 'label': label, 'scenario': scenario, 'pattern': pattern, 'vus': vus, 'started': utc(),
                     'queueCapacity': capacity, 'policyMode': policy, 'captchaMode': 'mock', 'btsEnabled': bts is not None,
                     'aiEnabled': False, 'iterationsPerVu': iterations, 'pollSeconds': poll, 'dwellSeconds': dwell, 'thinkSeconds': think,
                     'queueWaitTtlMs': WAIT_TTL_MS, 'queueAdmitTtlMs': ADMIT_TTL_MS, 'concert': self.concert, 'queueKeyPrefix': self.prefix,
                     'javaHeapMaxMiB': 512, 'hikariPoolMax': 10, 'tomcatMaxThreads': 200, 'seed': args.seed,
                     'containers': containers, 'logicalProcessors': os.cpu_count(), 'explicitClientLeave': True}

    def start_server(self, users):
        port = free_port()
        self.base = f'http://127.0.0.1:{port}'
        env = clean_env()
        env.update({'SERVER_PORT': str(port), 'DB_HOST': '127.0.0.1', 'DB_PORT': str(DEMO_DB['port']), 'DB_USERNAME': DEMO_DB['user'],
                    'DB_PASSWORD': DEMO_DB['password'], 'REDIS_HOST': '127.0.0.1', 'REDIS_PORT': str(REDIS['port']), 'REDIS_DATABASE': '0',
                    'QUEUE_KEY_PREFIX': self.prefix, 'QUEUE_CAPACITY': str(self.capacity), 'QUEUE_WAIT_TTL': 'PT30M', 'QUEUE_ADMIT_TTL': 'PT5M',
                    'HOLD_DURATION': 'PT5M', 'TEST_PAYMENT_IDENTIFIERS': PAYMENT, 'JPA_SHOW_SQL': 'false', 'DEMO_JOBS_ENABLED': 'true',
                    'BOOKING_ATTEMPTS_ENABLED': 'true', 'CHECKIN_ENABLED': 'false', 'CAPTCHA_MODE': 'mock',
                    'POLICY_DECISION_MODE': self.policy, 'BTS_SERVICE_ID': SERVICE, 'BTS_ENABLED': 'true' if self.bts else 'false'})
        if self.policy == 'mock':
            env['POLICY_MOCK_ACTIONS'] = json.dumps({u['id']: 'DELAY' for u in users if u['group'] == 'DELAY'}, separators=(',', ':'))
        if self.bts:
            env.update({'BTS_BASE_URL': self.bts.url, 'BTS_API_KEY': self.bts.key})
        self.server_log = (self.folder / 'server.log').open('w', encoding='utf-8')
        self.java = subprocess.Popen(['java', '-Xms128m', '-Xmx512m', '-XX:MaxMetaspaceSize=256m', '-jar', str(self.jar),
                                      '--server.address=127.0.0.1', '--spring.datasource.hikari.maximum-pool-size=10',
                                      '--server.tomcat.threads.max=200'], env=env, stdout=self.server_log, stderr=subprocess.STDOUT,
                                     creationflags=NO_WINDOW)
        self.sampler.java_pid = self.java.pid
        wait_http(self.base + '/api/v1/concerts', self.java, 180, self.folder / 'server.log')

    def fixture(self, seats):
        sql(DEMO_DB, f"""
SET SESSION cte_max_recursion_depth=100000;
INSERT INTO concerts(public_id,title,artist,venue,start_at,end_at,price_from,tagline,hue)
VALUES('{self.concert}','k6 load test','test','test',UTC_TIMESTAMP()+INTERVAL 1 DAY,UTC_TIMESTAMP()+INTERVAL 2 DAY,100,'perf fixture',0);
INSERT INTO concert_seats(concert_id,seat_code,row_label,seat_number,grade,price,state)
WITH RECURSIVE n(i) AS (SELECT 1 UNION ALL SELECT i+1 FROM n WHERE i<{seats})
SELECT (SELECT id FROM concerts WHERE public_id='{self.concert}'),CONCAT('S',LPAD(i,6,'0')),'A',i,'VIP',100,'AVAILABLE' FROM n;
""")

    def k6(self, users):
        cfg = {'iterations': self.iterations, 'pollSeconds': self.poll, 'dwellSeconds': self.dwell, 'thinkSeconds': self.think,
               'waitTimeoutSeconds': self.args.wait_timeout, 'waitTtlMs': WAIT_TTL_MS, 'admitTtlMs': ADMIT_TTL_MS, 'payment': PAYMENT,
               'maxDuration': f'{self.args.max_duration}s'}
        save(self.input_file, {'base': self.base, 'concert': self.concert, 'config': cfg,
                               'users': [{k: u[k] for k in ('n', 'token', 'group', 'captcha', 'arrive')} for u in users]})
        dashboard = free_port()
        env = clean_env()
        env.update({'PERF_INPUT': str(self.input_file), 'PERF_SUMMARY': str(self.folder / 'k6-summary.json'),
                    'K6_WEB_DASHBOARD': 'true', 'K6_WEB_DASHBOARD_HOST': '127.0.0.1', 'K6_WEB_DASHBOARD_PORT': str(dashboard),
                    'K6_WEB_DASHBOARD_PERIOD': '1s', 'K6_WEB_DASHBOARD_OPEN': 'false',
                    'K6_WEB_DASHBOARD_EXPORT': str(self.folder / 'k6-dashboard.html')})
        print(f'  k6 실행 중 — 실시간 대시보드: http://127.0.0.1:{dashboard}', flush=True)
        self.sampler.phase = 'measure'
        before = time.monotonic()
        with (self.folder / 'k6.log').open('w', encoding='utf-8') as log:
            process = subprocess.Popen(['k6', 'run', '--quiet', '--no-usage-report', '--log-format', 'raw', '--console-output',
                                        str(self.folder / 'events.jsonl'), str(HERE / 'queue-journey.js')], cwd=HERE, env=env,
                                       stdout=log, stderr=subprocess.STDOUT, creationflags=NO_WINDOW)
            self.sampler.k6_pid = process.pid
            while process.poll() is None:
                if self.sampler.unsafe.is_set() or time.monotonic() - before > self.args.max_duration + 60:
                    process.terminate(); process.wait(15)
                    raise RuntimeError('보호 중단: ' + (self.sampler.reason or 'k6 실행 시간 초과'))
                time.sleep(0.5)
        self.sampler.k6_pid = None
        self.sampler.phase = 'audit'
        self.meta['k6ExitCode'] = process.returncode
        self.meta['k6ElapsedSeconds'] = round(time.monotonic() - before, 2)
        if not (self.folder / 'k6-summary.json').exists():
            raise RuntimeError(f'k6 요약이 생성되지 않았습니다: {self.folder / "k6.log"}')
        return read(self.folder / 'k6-summary.json')

    def events(self):
        found = []
        for line in (self.folder / 'events.jsonl').read_text(encoding='utf-8', errors='replace').splitlines():
            start = line.find('{')
            if start >= 0:
                try:
                    found.append(json.loads(line[start:]))
                except ValueError:
                    pass
        return found

    def audit(self, summary):
        user_filter = f"u.public_user_id LIKE 'k18\\_{self.run}\\_%'"
        verify = (BACKEND / 'scripts/seat-concurrency/verify.sql').read_text(encoding='utf-8-sig').replace('__CONCERT__', self.concert)
        db = json.loads(sql(DEMO_DB, verify).splitlines()[-1]); db.pop('seats', None)
        outbox_sql = f"SELECT e.event_type,e.delivery_status,COUNT(*) FROM outbox_events e JOIN demo_users u ON u.id=e.user_id WHERE {user_filter} GROUP BY 1,2"
        outbox = rows(DEMO_DB, outbox_sql)
        if self.bts:  # 전송은 5초 주기 스케줄러가 한다. 전부 끝나거나 90초가 지날 때까지 기다린다.
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline and any(status in ('PENDING', 'IN_FLIGHT', 'RETRY') for _, status, _ in outbox):
                time.sleep(3); outbox = rows(DEMO_DB, outbox_sql)
        db['outboxByStatus'] = [{'eventType': t, 'status': s, 'count': int(c)} for t, s, c in outbox]
        if self.bts:
            mapped = [r[0] for r in rows(DEMO_DB, f"SELECT u.bts_user_id FROM demo_users u WHERE {user_filter} AND u.bts_user_id IS NOT NULL")]
            db['btsMappedUsers'] = len(mapped)
            if mapped:
                ids = ','.join("'" + m + "'" for m in mapped)
                db['btsBehaviorEvents'] = [{'eventType': t, 'count': int(c)} for t, c in rows(BTS_DB, f"SELECT event_type,COUNT(*) FROM behavior_event WHERE user_id IN ({ids}) GROUP BY 1")]
                db['btsPolicyDecisions'] = [{'context': x, 'action': a, 'count': int(c)} for x, a, c in rows(BTS_DB, f"SELECT context,action,COUNT(*) FROM policy_decision WHERE user_id IN ({ids}) GROUP BY 1,2")]
        redis = Redis()
        try:
            base = queue_base(self.prefix, self.concert)
            db['redisFinal'] = {key: redis.call('ZCARD', base + key) for key in ('waiting', 'waiting-delayed', 'admitted')}
        finally:
            redis.close()
        save(self.folder / 'db.json', db)
        expected = metric(summary, 'booking_created') or 0
        db['consistent'] = db['violations'] == 0 and db['bookings'] == expected and db['booked'] == expected
        return db

    def execute(self):
        print(f'[{self.label}] {self.vus} VU, 정원 {self.capacity}, 정책 {self.policy}, BTS {"ON" if self.bts else "OFF"}', flush=True)
        users = plan_users(self.run, self.vus, self.pattern, self.args)
        try:
            self.meta['hostBefore'] = preflight()
            self.meta['purgedRedisKeys'] = purge()
            self.fixture(self.vus * self.iterations)
            self.sampler = Sampler(self.folder / 'resources.jsonl', None, DEMO_DB['container'], REDIS['container'])
            if self.bts:
                self.sampler.extra['bts'] = self.bts.process.pid
            self.sampler.start()
            self.start_server(users)
            for user in users:
                user['token'] = api(self.base, 'POST', '/users', body={'userId': user['id']})['data']['token']
            save(self.folder / 'users-plan.json', [{k: u[k] for k in ('n', 'id', 'group', 'arrive')} for u in users])
            self.queue_sampler = QueueSampler(self.folder / 'queue-length.csv', queue_base(self.prefix, self.concert))
            self.queue_sampler.start()
            summary = self.k6(users)
            time.sleep(2)
            self.queue_sampler.close(); self.queue_sampler = None
            db = self.audit(summary)
            events = self.events()
            arrivals = [e['t'] for e in events if e['ev'] == 'arrive']
            booked = [e['t'] for e in events if e['ev'] == 'booked']
            elapsed = (max(booked) - min(arrivals)) / 1000 if arrivals and booked else None
            created, requests = metric(summary, 'booking_created') or 0, metric(summary, 'http_reqs') or 0
            row = {'scenario': self.scenario, 'label': self.label, 'pattern': self.pattern, 'run': self.run, 'vus': self.vus,
                   'queueCapacity': self.capacity, 'policyMode': self.policy, 'btsEnabled': self.bts is not None,
                   'iterationsPerVu': self.iterations, 'journeysPlanned': self.vus * self.iterations,
                   'journeysStarted': metric(summary, 'journey_started'), 'bookingsCreated': created,
                   'journeySuccessRate': metric(summary, 'journey_success', 'rate'),
                   'loadElapsedSeconds': elapsed, 'bookingTps': created / elapsed if elapsed else None,
                   'httpRequests': requests, 'http5xx': metric(summary, 'http_5xx'),
                   'http5xxRate': (metric(summary, 'http_5xx') or 0) / requests if requests else None,
                   'timeouts': metric(summary, 'timeouts'), 'networkFailures': metric(summary, 'network_failures'),
                   'businessRejections': metric(summary, 'business_rejections'), 'queueWaitTimeouts': metric(summary, 'queue_wait_timeouts'),
                   'apiAvgMs': metric(summary, 'api_latency', 'avg'), 'apiP95Ms': metric(summary, 'api_latency', 'p(95)'),
                   'journeyAvgMs': metric(summary, 'booking_journey', 'avg'), 'journeyP95Ms': metric(summary, 'booking_journey', 'p(95)'),
                   'queueWaitAvgMs': metric(summary, 'queue_wait', 'avg'), 'queueWaitP95Ms': metric(summary, 'queue_wait', 'p(95)'),
                   'queueWaitServerAvgMs': metric(summary, 'queue_wait_server', 'avg'),
                   'queueWaitServerP95Ms': metric(summary, 'queue_wait_server', 'p(95)'),
                   'processingAvgMs': metric(summary, 'booking_processing', 'avg'), 'processingP95Ms': metric(summary, 'booking_processing', 'p(95)'),
                   'apis': {name: {'avgMs': metric(summary, f'api_latency{{api:{name}}}', 'avg'),
                                   'p95Ms': metric(summary, f'api_latency{{api:{name}}}', 'p(95)'),
                                   'samples': metric(summary, f'api_latency{{api:{name}}}', 'count')}
                            for name in ('queue_join', 'queue_status', 'queue_leave', 'hold', 'confirm', 'captcha_challenge', 'captcha_verify')},
                   'db': db, 'k6ExitCode': self.meta['k6ExitCode'], 'folder': str(self.folder.relative_to(HERE))}
            self.sampler.close(); self.sampler = None
            row['resources'] = resource_summary(self.folder / 'resources.jsonl')
            self.meta.update({'status': 'completed', 'finished': utc()})
            save(self.folder / 'result.json', row)
            tps = f'{row["bookingTps"]:.2f}' if row['bookingTps'] else '미측정'
            print(f'  완료: 예매 {created}/{row["journeysPlanned"]}, TPS {tps}, 5xx {row["http5xx"]}, DB 정합 {db["consistent"]}', flush=True)
            return row
        except Exception as error:
            self.meta.update({'status': 'failed_or_resource_stopped', 'error': str(error), 'finished': utc()})
            raise
        finally:
            save(self.folder / 'environment.json', self.meta)
            if self.queue_sampler:
                self.queue_sampler.close()
            if self.sampler:
                self.sampler.close()
            if self.java and self.java.poll() is None:
                self.java.terminate()
                try:
                    self.java.wait(20)
                except subprocess.TimeoutExpired:
                    self.java.kill()
            if self.server_log:
                self.server_log.close()
            self.input_file.unlink(missing_ok=True)   # 세션 토큰이 든 임시 입력은 남기지 않는다


def destination(args, name):
    folder = Path(args.out).resolve() if args.out else HERE / 'results' / (datetime.now().strftime('%Y%m%d-%H%M%S') + '-' + name)
    folder.relative_to(HERE / 'results')
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def finish(folder, results):
    save(folder / 'results.json', results)
    plot = subprocess.run([sys.executable, str(HERE / 'plot.py'), str(folder)], creationflags=NO_WINDOW)
    if plot.returncode:
        print('그래프 생성 실패: python perf/plot.py ' + str(folder) + ' 로 다시 시도하세요.', flush=True)
    print('결과: ' + str(folder), flush=True)


def run_s1(args, folder, jar, containers, results):
    patterns = ['simul', 'delay-first'] if args.pattern == 'both' else [args.pattern]
    for pattern in patterns:
        results.append(Condition(folder / f's1-{pattern}-{args.vus}vu', f's1-{pattern}-{args.vus}vu', 's1', pattern, args.vus,
                                 args.capacity, 'mock', args, jar, containers, poll=1.0, dwell=args.dwell).execute())
        save(folder / 'results.json', results)


def run_pair(args, folder, jar, containers, results, scenario, conditions):
    """conditions: [(이름, 정원, 정책, bts)]. 반복마다 순서를 뒤집어 순서 효과를 줄인다."""
    for repeat in range(1, args.repeats + 1):
        ordered = conditions if repeat % 2 else list(reversed(conditions))
        for name, capacity, policy, bts in ordered:
            label = f'{scenario}-{name}-{args.vus}vu-run{repeat}'
            row = Condition(folder / label, label, scenario, 'load', args.vus, capacity, policy, args, jar, containers, bts=bts,
                            iterations=args.iterations, poll=0.5, think=1.0).execute()
            row['condition'], row['repeat'] = name, repeat
            results.append(row); save(folder / 'results.json', results)
            time.sleep(args.cooldown)


def main():
    parser = argparse.ArgumentParser(description='#18 k6 대기열 부하 테스트')
    parser.add_argument('scenario', choices=['s1', 's2', 's3', 'pilot'])
    parser.add_argument('--vus', type=int)
    parser.add_argument('--pattern', choices=['simul', 'delay-first', 'both'], default='both', help='S1 도착 패턴')
    parser.add_argument('--capacity', type=int, help='S1 정원(기본 10), S3 정원(기본 50)')
    parser.add_argument('--limited', type=int, default=50, help='S2 유입 제어 적용 조건의 정원')
    parser.add_argument('--unlimited', type=int, default=100000, help='S2 유입 제어 미적용 조건의 정원')
    parser.add_argument('--delay-ratio', type=float, default=0.3)
    parser.add_argument('--ramp', type=float, default=10.0, help='동시 진입/부하 시나리오의 도착 구간(초)')
    parser.add_argument('--delay-window', type=float, default=2.0, help='delay-first: DELAY 사용자가 도착하는 구간(초)')
    parser.add_argument('--normal-start', type=float, default=3.0, help='delay-first: 정상 사용자 유입 시작(초)')
    parser.add_argument('--normal-rate', type=float, default=5.0, help='delay-first: 정상 사용자 유입률(명/초)')
    parser.add_argument('--dwell', type=float, default=3.0, help='S1: 입장 후 체류 시간(초)')
    parser.add_argument('--iterations', type=int, default=3, help='S2/S3: VU당 예매 여정 수')
    parser.add_argument('--repeats', type=int, default=1)
    parser.add_argument('--cooldown', type=float, default=20.0, help='S2/S3 조건 사이 휴지(초)')
    parser.add_argument('--wait-timeout', type=int, default=600)
    parser.add_argument('--max-duration', type=int, default=900)
    parser.add_argument('--seed', type=int, default=18)
    parser.add_argument('--admin-repo', default=str(ROOT.parent / 'ticket-fds-admin'))
    parser.add_argument('--skip-build', action='store_true')
    parser.add_argument('--skip-bts', action='store_true', help='pilot에서 S3(BTS)를 건너뛴다')
    parser.add_argument('--out', help='결과 디렉터리 (perf/results 아래)')
    args = parser.parse_args()
    if not 0 < args.delay_ratio < 1 or args.repeats < 1 or args.iterations < 1:
        raise ValueError('인자 범위를 확인하세요.')

    preflight()
    name = args.scenario if args.scenario == 'pilot' else f'{args.scenario}-{args.vus or {"s1": 100, "s2": 200, "s3": 100}[args.scenario]}vu'
    folder = destination(args, name)
    need_bts = args.scenario == 's3' or (args.scenario == 'pilot' and not args.skip_bts)
    containers = ensure_containers(need_bts)
    jar = build_jar(BACKEND, args.skip_build)
    results, bts = [], None
    try:
        if args.scenario == 's1':
            args.vus, args.capacity = args.vus or 100, args.capacity or 10
            run_s1(args, folder, jar, containers, results)
        elif args.scenario == 's2':
            args.vus = args.vus or 200
            run_pair(args, folder, jar, containers, results, 's2',
                     [('control-off', args.unlimited, 'disabled', None), ('control-on', args.limited, 'disabled', None)])
        elif args.scenario == 's3':
            args.vus, args.capacity = args.vus or 100, args.capacity or 50
            bts = Bts(args.admin_repo, folder, args.skip_build)
            run_pair(args, folder, jar, containers, results, 's3',
                     [('bts-off', args.capacity, 'disabled', None), ('bts-on', args.capacity, 'bts', bts)])
        else:  # 10 VU 사전 점검: 모든 경로가 끝까지 도는지만 본다. 성능 수치로 쓰지 않는다.
            args.vus, args.capacity, args.normal_rate, args.iterations, args.cooldown = 10, 2, 2.0, 2, 3.0
            args.ramp, args.limited = 3.0, 3
            run_s1(args, folder, jar, containers, results)
            run_pair(args, folder, jar, containers, results, 's2',
                     [('control-off', args.unlimited, 'disabled', None), ('control-on', args.limited, 'disabled', None)])
            if not args.skip_bts:
                bts = Bts(args.admin_repo, folder, args.skip_build)
                run_pair(args, folder, jar, containers, results, 's3',
                         [('bts-off', args.limited, 'disabled', None), ('bts-on', args.limited, 'bts', bts)])
    finally:
        if bts:
            bts.close()
        if results:
            finish(folder, results)


if __name__ == '__main__':
    try:
        main()
    except RuntimeError as error:
        print('중단: ' + str(error), file=sys.stderr, flush=True)
        sys.exit(2)
