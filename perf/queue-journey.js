// #18 대기열 부하 테스트 여정. perf/run.py가 만든 입력 파일로만 실행한다.
// VU 1개 = 고유 사용자 1명. 사용자별 도착 시각·그룹은 실행기가 정해 입력 파일에 넣는다.
// 이벤트(등록·폴링·입장·예매)는 console.log 한 줄 JSON으로 남기고, 실행기가 --console-output 파일로 받는다.
import http from 'k6/http';
import exec from 'k6/execution';
import { sleep } from 'k6';
import { Counter, Rate, Trend } from 'k6/metrics';

const input = JSON.parse(open(__ENV.PERF_INPUT));
const users = input.users;   // [{n, token, group, captcha, arrive}]
const cfg = input.config;    // {iterations, pollSeconds, dwellSeconds, thinkSeconds, waitTimeoutSeconds, waitTtlMs, admitTtlMs, payment, maxDuration}
const api = input.base + '/api/v1';
const concert = input.concert;

const apiLatency = new Trend('api_latency', true);
const queueWait = new Trend('queue_wait', true);               // 클라이언트 관측: 등록 요청 시작 ~ ADMITTED 응답 수신
const queueWaitServer = new Trend('queue_wait_server', true);  // Redis 시계: 입장 시각 - 등록 시각 (expiresAt - TTL)
const journey = new Trend('booking_journey', true);            // 여정 시작 ~ 확정 응답 (체류·think 제외)
const processing = new Trend('booking_processing', true);      // 선점 요청 시작 ~ 확정 응답
const created = new Counter('booking_created');
const started = new Counter('journey_started');
const admitted = new Counter('admissions_observed');
const rejected = new Counter('business_rejections');
const timeouts = new Counter('timeouts');
const server5xx = new Counter('http_5xx');
const networkFailures = new Counter('network_failures');
const waitTimeouts = new Counter('queue_wait_timeouts');
const success = new Rate('journey_success');

// 하위 지표가 요약 JSON에 나오도록 항상 참인 임계값을 건다. 합격 기준이 아니다.
const thresholds = {};
for (const name of ['queue_join', 'queue_status', 'queue_leave', 'hold', 'confirm', 'captcha_challenge', 'captcha_verify'])
  thresholds[`api_latency{api:${name}}`] = ['p(95)>=0'];
for (const group of ['ALLOW', 'DELAY']) {
  thresholds[`queue_wait{group:${group}}`] = ['p(95)>=0'];
  thresholds[`queue_wait_server{group:${group}}`] = ['p(95)>=0'];
}

export const options = {
  scenarios: {
    journey: { executor: 'per-vu-iterations', vus: users.length, iterations: cfg.iterations, maxDuration: cfg.maxDuration },
  },
  thresholds,
  summaryTrendStats: ['avg', 'min', 'med', 'max', 'p(90)', 'p(95)', 'count'],
  systemTags: ['status', 'method', 'name', 'scenario', 'expected_response'],
};

function emit(me, iteration, event, extra) {
  console.log(JSON.stringify(Object.assign({ t: Date.now(), u: me.n, g: me.group, i: iteration, ev: event }, extra || {})));
}

function send(name, method, path, me, body, headers) {
  const res = http.request(method, api + path, body === null ? null : JSON.stringify(body), {
    headers: Object.assign({ Authorization: `Bearer ${me.token}`, 'Content-Type': 'application/json' }, headers || {}),
    timeout: '15s', tags: { name, api: name },
    responseCallback: http.expectedStatuses(200, 201, 400, 403, 409, 410, 429),
  });
  apiLatency.add(res.timings.duration, { api: name });
  server5xx.add(res.status >= 500 ? 1 : 0, { api: name });
  timeouts.add(res.error_code === 1050 ? 1 : 0, { api: name });
  networkFailures.add(res.status === 0 && res.error_code !== 1050 ? 1 : 0, { api: name });
  if (res.status >= 400 && res.status < 500) {
    let code = 'UNKNOWN';
    try { code = res.json('code'); } catch (_) { /* 본문 없음 */ }
    rejected.add(1, { api: name, code });
  } else rejected.add(0, { api: name });
  return res;
}

// Mock CAPTCHA는 "12 + 34 = ?" 형태의 산술 문제다. 서버 검증을 우회하지 않고 실제 API로 푼다.
function solveCaptcha(me, iteration) {
  const challenge = send('captcha_challenge', 'POST', `/concerts/${concert}/queue/captcha-challenges`, me, null);
  if (challenge.status !== 200) { emit(me, iteration, 'error', { at: 'captcha_challenge', http: challenge.status }); return null; }
  const parts = String(challenge.json('data.question')).split(' ');
  const verified = send('captcha_verify', 'POST', `/concerts/${concert}/queue/captcha-verifications`, me,
    { challengeId: challenge.json('data.challengeId'), answer: String(Number(parts[0]) + Number(parts[2])) });
  if (verified.status !== 200) { emit(me, iteration, 'error', { at: 'captcha_verify', http: verified.status }); return null; }
  return verified.json('data.captchaToken');
}

export default function () {
  const me = users[__VU - 1];
  const iteration = exec.vu.iterationInScenario;
  if (iteration === 0) sleep(me.arrive);   // 실행기가 정한 도착 시각
  const begin = Date.now();
  started.add(1);
  emit(me, iteration, 'arrive');
  let ok = false, hold = null, joined = false;
  try {
    const headers = {};
    if (me.captcha) {
      const token = solveCaptcha(me, iteration);
      if (!token) return;
      headers['X-Captcha-Token'] = token;
    }
    let res = send('queue_join', 'POST', `/concerts/${concert}/queue`, me, null, headers);
    if (res.status !== 200 && res.status !== 201) {
      let code = 'UNKNOWN';
      try { code = res.json('code'); } catch (_) { /* 본문 없음 */ }
      emit(me, iteration, 'error', { at: 'queue_join', http: res.status, code });
      return;
    }
    joined = true;
    let state = res.json('data.status'), position = res.json('data.position'), expires = Date.parse(res.json('data.expiresAt'));
    const waitExpires = state === 'WAITING' ? expires : null;   // 등록 시각 + 대기 TTL (등록 시 한 번만 기록됨)
    emit(me, iteration, 'join', { st: state, pos: position, exp: expires });
    while (state === 'WAITING') {
      if (Date.now() - begin > cfg.waitTimeoutSeconds * 1000) {
        waitTimeouts.add(1); emit(me, iteration, 'wait_timeout', { pos: position });
        return;
      }
      sleep(cfg.pollSeconds);
      res = send('queue_status', 'GET', `/concerts/${concert}/queue/me`, me, null);
      if (res.status !== 200) { emit(me, iteration, 'error', { at: 'queue_status', http: res.status }); return; }
      state = res.json('data.status'); position = res.json('data.position');
      expires = res.json('data.expiresAt') ? Date.parse(res.json('data.expiresAt')) : null;
      emit(me, iteration, 'poll', { st: state, pos: position, exp: expires });
    }
    if (state !== 'ADMITTED') { emit(me, iteration, 'error', { at: 'queue_state', st: state }); return; }
    admitted.add(1);
    queueWait.add(Date.now() - begin, { group: me.group });
    // 입장 expiresAt = 입장 시각 + 입장 TTL, 대기 expiresAt = 등록 시각 + 대기 TTL (둘 다 Redis TIME, 갱신 없음).
    const serverWait = waitExpires === null ? 0 : (expires - cfg.admitTtlMs) - (waitExpires - cfg.waitTtlMs);
    queueWaitServer.add(serverWait, { group: me.group });
    emit(me, iteration, 'admit', { exp: expires, waitServerMs: serverWait });

    const businessStart = Date.now();
    const seat = 'S' + String((__VU - 1) * cfg.iterations + iteration + 1).padStart(6, '0');
    res = send('hold', 'POST', `/concerts/${concert}/seat-holds`, me, { seatIds: [seat] });
    if (res.status !== 201) {
      let code = 'UNKNOWN';
      try { code = res.json('code'); } catch (_) { /* 본문 없음 */ }
      emit(me, iteration, 'error', { at: 'hold', http: res.status, code });
      return;
    }
    hold = res.json('data.holdId');
    res = send('confirm', 'POST', '/bookings', me, { holdId: hold, paymentIdentifier: cfg.payment });
    if (res.status !== 201) { emit(me, iteration, 'error', { at: 'confirm', http: res.status }); return; }
    ok = res.json('success') === true;
    if (ok) {
      created.add(1);
      processing.add(Date.now() - businessStart);
      journey.add(Date.now() - begin, { group: me.group });
      emit(me, iteration, 'booked', { journeyMs: Date.now() - begin });
    }
    if (cfg.dwellSeconds > 0) sleep(cfg.dwellSeconds);   // 입장 자리를 차지하는 체류 시간 모사
  } finally {
    success.add(ok);
    if (!ok && hold) send('hold_cleanup', 'DELETE', `/seat-holds/${hold}`, me, null);
    // 입장 자리는 서버가 자동 반환하지 않는다. 클라이언트가 기존 leave API를 호출한다.
    if (joined) { send('queue_leave', 'DELETE', `/concerts/${concert}/queue/me`, me, null); emit(me, iteration, 'leave'); }
    if (iteration + 1 < cfg.iterations && cfg.thinkSeconds > 0) sleep(cfg.thinkSeconds);
  }
}

export function handleSummary(data) {
  data.experiment = { vus: users.length, config: cfg };
  return { [__ENV.PERF_SUMMARY]: JSON.stringify(data, null, 2) };
}
