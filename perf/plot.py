"""perf/run.py 결과로 발표용 PNG·CSV·표를 만든다. 측정값만 그리고, 없는 값은 '미측정'으로 남긴다.

사용: python perf/plot.py perf/results/<결과 디렉터리> [--out <출력 디렉터리>]
--out을 주면 원본 디렉터리는 읽기만 하고 모든 산출물을 출력 디렉터리에 쓴다 (기존 PNG·CSV 보존).
"""
import argparse
import csv
import json
from pathlib import Path
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt

sys.stdout.reconfigure(encoding='utf-8')

BLUE, ORANGE, AQUA = '#2a78d6', '#eb6834', '#1baf7a'     # 범주 팔레트 1~3번 (고정 순서)
INK, MUTED, GRID, SURFACE = '#0b0b0b', '#52514e', '#e4e3df', '#fcfcfb'
COLOR = {'ALLOW': BLUE, 'DELAY': ORANGE}
NAME = {'ALLOW': '정상 사용자 (ALLOW)', 'DELAY': '의심 사용자 (DELAY)'}
PATTERN = {'simul': '동시 진입', 'delay-first': 'DELAY 선진입 후 정상 사용자 지속 유입'}
plt.rcParams.update({'font.family': 'Malgun Gothic', 'axes.unicode_minus': False, 'figure.facecolor': SURFACE,
                     'axes.facecolor': SURFACE, 'savefig.facecolor': SURFACE, 'axes.edgecolor': GRID, 'axes.labelcolor': MUTED,
                     'xtick.color': MUTED, 'ytick.color': MUTED, 'text.color': INK, 'axes.grid': True, 'grid.color': GRID,
                     'grid.linewidth': 0.8, 'axes.spines.top': False, 'axes.spines.right': False, 'font.size': 11,
                     'axes.titlesize': 14, 'axes.titlepad': 30, 'axes.axisbelow': True, 'axes.titleweight': 'bold', 'axes.titlelocation': 'left', 'legend.frameon': False})


def load(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def events(path):
    found = []
    for line in path.read_text(encoding='utf-8', errors='replace').splitlines():
        start = line.find('{')
        if start >= 0:
            try:
                found.append(json.loads(line[start:]))
            except ValueError:
                pass
    return found


def percentile(values, p):
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * p / 100
    low = int(k); high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (k - low)


def aggregate(values):
    """반복 실행의 집계 기준: 산술평균. 표·CSV의 '평균' 행과 그래프 막대가 모두 이 함수를 쓴다."""
    found = [v for v in values if v is not None]
    return sum(found) / len(found) if found else None


def show(value, digits=1, unit=''):
    return '미측정' if value is None else f'{value:.{digits}f}{unit}' if isinstance(value, float) else f'{value}{unit}'


def write_csv(path, fields, records):
    with path.open('w', encoding='utf-8-sig', newline='') as file:
        writer = csv.DictWriter(file, fields, extrasaction='ignore'); writer.writeheader(); writer.writerows(records)


def markdown(fields, records, labels=None):
    labels = labels or fields
    lines = ['| ' + ' | '.join(labels) + ' |', '|' + '---|' * len(fields)]
    lines += ['| ' + ' | '.join(str(r.get(f, '')) for f in fields) + ' |' for r in records]
    return '\n'.join(lines)


def subtitle(meta):
    return f'{meta["vus"]} VU · 정원 {meta["queueCapacity"]} · {PATTERN.get(meta["pattern"], meta["pattern"])}'


def s1(folder, out=None):
    """사용자별 순번·입장 순서. 대기 시간은 Redis 시계(expiresAt - TTL)로 계산한다. 산출물은 out(기본: folder)에 쓴다."""
    out = out or folder
    out.mkdir(parents=True, exist_ok=True)
    meta = load(folder / 'environment.json')
    wait_ttl, admit_ttl = meta['queueWaitTtlMs'], meta['queueAdmitTtlMs']
    log = [e for e in events(folder / 'events.jsonl') if e.get('i', 0) == 0]
    if not log:
        return None
    origin = min(e['t'] for e in log)
    users = {}
    for e in sorted(log, key=lambda e: e['t']):
        u = users.setdefault(e['u'], {'user': e['u'], 'group': e['g'], 'track': [], 'errors': []})
        if e['ev'] == 'arrive':
            u['arriveClientS'] = (e['t'] - origin) / 1000
        elif e['ev'] == 'join':
            u['joinClientS'], u['joinStatus'], u['joinPosition'] = (e['t'] - origin) / 1000, e['st'], e.get('pos')
            # 등록 expiresAt: WAITING이면 등록 시각+대기 TTL, 즉시 ADMITTED면 입장 시각+입장 TTL
            u['joinServerMs'] = e['exp'] - (wait_ttl if e['st'] == 'WAITING' else admit_ttl)
            if e['st'] == 'WAITING':
                u['track'].append(((e['t'] - origin) / 1000, e['pos']))
        elif e['ev'] == 'poll' and e.get('st') == 'WAITING':
            u['track'].append(((e['t'] - origin) / 1000, e['pos']))
        elif e['ev'] == 'admit':
            u['admitClientS'], u['admitServerMs'] = (e['t'] - origin) / 1000, e['exp'] - admit_ttl
        elif e['ev'] == 'booked':
            u['bookedClientS'] = (e['t'] - origin) / 1000
        elif e['ev'] in ('error', 'wait_timeout'):
            u['errors'].append(e.get('at', e['ev']))
    joined = [u for u in users.values() if 'joinServerMs' in u]
    server_origin = min(u['joinServerMs'] for u in joined) if joined else 0
    for order, u in enumerate(sorted(joined, key=lambda u: (u['joinServerMs'], u['joinClientS'])), 1):
        u['arrivalOrder'] = order
    done = [u for u in joined if 'admitServerMs' in u]
    # 같은 Lua 실행에서 함께 입장한 사용자는 입장 시각이 같다. 그 안에서는 등록 순서로 번호를 붙인다.
    for order, u in enumerate(sorted(done, key=lambda u: (u['admitServerMs'], u['arrivalOrder'])), 1):
        u['admitOrder'] = order
    for u in users.values():
        positions = [p for _, p in u['track']]
        u['joinServerS'] = (u['joinServerMs'] - server_origin) / 1000 if 'joinServerMs' in u else None
        u['admitServerS'] = (u['admitServerMs'] - server_origin) / 1000 if 'admitServerMs' in u else None
        u['waitServerS'] = (u['admitServerMs'] - u['joinServerMs']) / 1000 if 'admitServerMs' in u else None
        u['waitClientS'] = u['admitClientS'] - u['arriveClientS'] if 'admitClientS' in u else None
        u['maxPosition'] = max(positions) if positions else None
        u['positionRise'] = max(positions) - positions[0] if positions else None     # 첫 관측 순번 대비 최대 증가폭
        u['positionIncreaseObservations'] = sum(1 for a, b in zip(positions, positions[1:]) if b > a)
        u['errors'] = ';'.join(u['errors'])
    ordered = sorted(users.values(), key=lambda u: u['user'])
    write_csv(out / 'users.csv', ['user', 'group', 'arrivalOrder', 'admitOrder', 'joinStatus', 'joinPosition', 'maxPosition',
                                  'positionRise', 'positionIncreaseObservations', 'arriveClientS', 'joinClientS', 'admitClientS',
                                  'bookedClientS', 'joinServerS', 'admitServerS', 'waitServerS', 'waitClientS', 'errors'], ordered)
    write_csv(out / 'positions.csv', ['user', 'group', 'tClientS', 'position'],
              [{'user': u['user'], 'group': u['group'], 'tClientS': round(t, 3), 'position': p} for u in ordered for t, p in u['track']])

    table = []
    for group in ('ALLOW', 'DELAY'):
        members = [u for u in ordered if u['group'] == group]
        waits = [u['waitServerS'] for u in members if u['waitServerS'] is not None]
        orders = [u['admitOrder'] for u in members if 'admitOrder' in u]
        rises = [u['positionRise'] for u in members if u['positionRise'] is not None]
        table.append({'group': group, 'users': len(members), 'admitted': len(waits),
                      'waitAvgS': show(sum(waits) / len(waits) if waits else None, 2), 'waitP50S': show(percentile(waits, 50), 2),
                      'waitP95S': show(percentile(waits, 95), 2), 'waitMaxS': show(max(waits) if waits else None, 2),
                      'admitOrderAvg': show(sum(orders) / len(orders) if orders else None, 1),
                      'usersWithPositionRise': sum(1 for r in rises if r > 0), 'maxPositionRise': max(rises) if rises else '미측정'})
    fields = ['group', 'users', 'admitted', 'waitAvgS', 'waitP50S', 'waitP95S', 'waitMaxS', 'admitOrderAvg', 'usersWithPositionRise', 'maxPositionRise']
    labels = ['그룹', '사용자', '입장', '대기 평균(초)', '대기 p50(초)', '대기 p95(초)', '대기 최대(초)', '평균 입장 순서', '순번 증가 관측 사용자', '최대 순번 증가폭']
    write_csv(out / 'group-wait.csv', fields, table)
    text = f'### {meta["label"]} — {subtitle(meta)}\n\n대기 시간은 Redis 시계 기준(입장 시각 − 등록 시각)이다.\n\n' + markdown(fields, table, labels)
    (out / 'group-wait.md').write_text(text + '\n', encoding='utf-8')
    counts = {g: sum(1 for u in ordered if u['group'] == g) for g in COLOR}

    # 1) 사용자별 대기 순번 변화
    fig, ax = plt.subplots(figsize=(12, 6.2), dpi=160)
    for group in ('ALLOW', 'DELAY'):
        for u in (u for u in ordered if u['group'] == group):
            track = list(u['track'])
            if track and 'admitClientS' in u:
                track.append((u['admitClientS'], 0))
            if track:
                ax.plot([t for t, _ in track], [p for _, p in track], color=COLOR[group], linewidth=1.1, alpha=0.5)
        ax.plot([], [], color=COLOR[group], linewidth=2, label=f'{NAME[group]} {counts[group]}명')
    ax.set_title('사용자별 대기 순번 변화'); ax.set_xlabel('첫 도착 이후 경과 시간 (초)'); ax.set_ylabel('표시 순번 (0 = 입장)')
    ax.text(0, 1.02, subtitle(meta) + ' · 선 1개 = 사용자 1명', transform=ax.transAxes, color=MUTED, fontsize=10, va='bottom')
    ax.set_ylim(bottom=0); ax.set_xlim(left=0); ax.legend(loc='upper center', bbox_to_anchor=(0.5, -0.13), ncol=3, fontsize=10)
    fig.tight_layout(); fig.savefig(out / '01-position-trajectories.png'); plt.close(fig)

    # 2) 도착 순서 vs 입장 순서
    fig, ax = plt.subplots(figsize=(8, 7.2), dpi=160)
    for group in ('ALLOW', 'DELAY'):
        points = [u for u in done if u['group'] == group]
        ax.scatter([u['arrivalOrder'] for u in points], [u['admitOrder'] for u in points], s=34, color=COLOR[group],
                   edgecolors=SURFACE, linewidths=0.8, label=f'{NAME[group]} {len(points)}명', zorder=3)
    limit = len(joined) + 1
    ax.plot([0, limit], [0, limit], color=MUTED, linewidth=1, linestyle='--', zorder=2)
    ax.text(0.98, 0.03, '점선: 도착 순서 = 입장 순서 (점선 위 = 도착보다 늦게 입장)', transform=ax.transAxes, color=MUTED,
            fontsize=9, ha='right', va='bottom')
    ax.set_title('도착 순서와 입장 순서'); ax.set_xlabel('대기열 등록 순서'); ax.set_ylabel('입장 순서')
    ax.text(0, 1.02, subtitle(meta), transform=ax.transAxes, color=MUTED, fontsize=10, va='bottom')
    ax.set_xlim(0, limit); ax.set_ylim(0, limit); ax.legend(loc='upper center', bbox_to_anchor=(0.5, -0.1), ncol=2, fontsize=10)
    fig.tight_layout(); fig.savefig(out / '02-arrival-vs-admission.png'); plt.close(fig)

    # 3) 일반/후순위 대기열 길이 (Redis ZCARD 1초 표본)
    path = folder / 'queue-length.csv'
    if path.exists():
        with path.open(encoding='utf-8') as file:
            samples = list(csv.DictReader(file))
        if samples:
            t = [(int(s['localMs']) - origin) / 1000 for s in samples]
            fig, ax = plt.subplots(figsize=(12, 5.4), dpi=160)
            for key, label, color in [('waiting', '일반 대기열 (waiting)', BLUE), ('waitingDelayed', '후순위 대기열 (waiting-delayed)', ORANGE),
                                      ('admitted', '입장 중 (admitted)', AQUA)]:
                ax.plot(t, [int(s[key]) for s in samples], color=color, linewidth=2, label=label)
            ax.set_title('일반/후순위 대기열 길이 변화'); ax.set_xlabel('첫 도착 이후 경과 시간 (초)'); ax.set_ylabel('인원 (명)')
            ax.text(0, 1.02, subtitle(meta) + ' · Redis ZCARD 1초 표본', transform=ax.transAxes, color=MUTED, fontsize=10, va='bottom')
            ax.set_ylim(bottom=0); ax.set_xlim(left=min(0, t[0])); ax.legend(loc='upper center', bbox_to_anchor=(0.5, -0.13), ncol=3, fontsize=10)
            fig.tight_layout(); fig.savefig(out / '03-queue-length.png'); plt.close(fig)

    # 4) 그룹별 대기 시간 (평균·p95)
    fig, ax = plt.subplots(figsize=(7.5, 5), dpi=160)
    stats = [('평균', lambda w: sum(w) / len(w)), ('p95', lambda w: percentile(w, 95))]
    for gi, group in enumerate(('ALLOW', 'DELAY')):
        waits = [u['waitServerS'] for u in ordered if u['group'] == group and u['waitServerS'] is not None]
        if not waits:
            continue
        values = [f(waits) for _, f in stats]
        bars = ax.bar([i + (gi - 0.5) * 0.36 for i in range(len(stats))], values, width=0.32, color=COLOR[group], label=NAME[group])
        for bar, value in zip(bars, values):
            ax.text(bar.get_x() + bar.get_width() / 2, value, f'{value:.1f}초', ha='center', va='bottom', fontsize=10)
    ax.set_xticks(range(len(stats))); ax.set_xticklabels([name for name, _ in stats])
    ax.set_title('그룹별 대기 시간'); ax.set_ylabel('대기 시간 (초, Redis 시계)'); ax.grid(axis='x', visible=False)
    ax.text(0, 1.02, subtitle(meta), transform=ax.transAxes, color=MUTED, fontsize=10, va='bottom'); ax.legend(loc='upper center', bbox_to_anchor=(0.5, -0.13), ncol=3, fontsize=10)
    fig.tight_layout(); fig.savefig(out / '04-wait-by-group.png'); plt.close(fig)
    return text


COMPARE = {'s2': ('대기열 유입 제어 적용 전후', {'control-off': '유입 제어 미적용', 'control-on': '유입 제어 적용'},
                  '양쪽 모두 Redis 대기열 API를 사용한다. 차이는 QUEUE_CAPACITY(입장 정원)뿐이며 "Redis 적용 전후" 비교가 아니다.'),
           's3': ('BTS 연동 전후 (AI 제외)', {'bts-off': 'BTS 연동 OFF', 'bts-on': 'BTS 연동 ON'},
                  'AI 서버를 실행하지 않았다. AI 추론을 포함한 BTS 전체 성능이 아니라 정책 결정·사용자 등록·이벤트 전송 연동의 오버헤드다.')}


def _resource(r, key):
    return ((r.get('resources') or {}).get(key) or {}).get('avg')


# 조건 비교에 쓰는 수치 지표: (필드, 값 추출, 소수 자리, 단위). 실행별 행과 '평균' 행, 그래프가 같은 추출 함수를 쓴다.
MEASURES = [('bookingTps', lambda r: r['bookingTps'], 2, ''), ('apiAvgMs', lambda r: r['apiAvgMs'], 1, ''),
            ('apiP95Ms', lambda r: r['apiP95Ms'], 1, ''), ('joinP95Ms', lambda r: r['apis']['queue_join']['p95Ms'], 1, ''),
            ('holdAvgMs', lambda r: r['apis']['hold']['avgMs'], 1, ''), ('holdP95Ms', lambda r: r['apis']['hold']['p95Ms'], 1, ''),
            ('confirmAvgMs', lambda r: r['apis']['confirm']['avgMs'], 1, ''), ('confirmP95Ms', lambda r: r['apis']['confirm']['p95Ms'], 1, ''),
            ('queueWaitAvgMs', lambda r: r['queueWaitServerAvgMs'], 1, ''), ('queueWaitP95Ms', lambda r: r['queueWaitServerP95Ms'], 1, ''),
            ('journeyAvgMs', lambda r: r['journeyAvgMs'], 1, ''), ('journeyP95Ms', lambda r: r['journeyP95Ms'], 1, ''),
            ('http5xxRate', lambda r: r['http5xxRate'] * 100 if r['http5xxRate'] is not None else None, 3, '%'),
            ('javaCpuAvg', lambda r: _resource(r, 'javaCpuPercentHost'), 1, '%'),
            ('k6CpuAvg', lambda r: _resource(r, 'k6CpuPercentHost'), 1, '%'),
            ('hostFreeMinMiB', lambda r: (r.get('resources') or {}).get('hostAvailableMiBMin'), 0, '')]
COUNTS = ['http5xx', 'timeouts', 'networkFailures']


def _float(value):
    return None if value is None else float(value)


def compare(folder, results, scenario, out=None):
    out = out or folder
    out.mkdir(parents=True, exist_ok=True)
    title, names, caveat = COMPARE[scenario]
    selected = [r for r in results if r['scenario'] == scenario]
    if not selected:
        return None
    conditions = [c for c in names if any(r.get('condition') == c for r in selected)]
    records = []
    for r in selected:      # 실행별 실제 측정값 (실행 순서 그대로)
        outbox = ', '.join(f'{o["eventType"]}/{o["status"]} {o["count"]}' for o in r['db'].get('outboxByStatus', [])) or '없음'
        record = {'condition': names.get(r.get('condition'), r['label']), 'repeat': r.get('repeat'), 'vus': r['vus'],
                  'queueCapacity': r['queueCapacity'], 'bookings': f'{r["bookingsCreated"]}/{r["journeysPlanned"]}',
                  'dbConsistent': r['db'].get('consistent'), 'outbox': outbox}
        record.update({key: show(_float(pick(r)), digits, unit) for key, pick, digits, unit in MEASURES})
        record.update({key: r[key] for key in COUNTS})
        if scenario == 's3':
            record['btsEvents'] = ', '.join(f'{e["eventType"]} {e["count"]}' for e in r['db'].get('btsBehaviorEvents', [])) or ('없음' if r['btsEnabled'] else '해당 없음')
            record['btsDecisions'] = ', '.join(f'{d["context"]}/{d["action"]} {d["count"]}' for d in r['db'].get('btsPolicyDecisions', [])) or ('없음' if r['btsEnabled'] else '해당 없음')
        records.append(record)
    for condition in conditions:      # 집계값: 조건별 반복 실행의 산술평균 (건수는 합계). 반복이 1회면 만들지 않는다.
        group = [r for r in selected if r.get('condition') == condition]
        if len(group) < 2:
            continue
        record = {'condition': names[condition], 'repeat': f'평균 (n={len(group)})', 'vus': group[0]['vus'],
                  'queueCapacity': group[0]['queueCapacity'],
                  'bookings': f'{sum(r["bookingsCreated"] for r in group)}/{sum(r["journeysPlanned"] for r in group)}',
                  'dbConsistent': all(r['db'].get('consistent') for r in group), 'outbox': '', 'btsEvents': '', 'btsDecisions': ''}
        record.update({key: show(aggregate([_float(pick(r)) for r in group]), digits, unit) for key, pick, digits, unit in MEASURES})
        record.update({key: sum(r[key] or 0 for r in group) for key in COUNTS})
        records.append(record)
    fields = ['condition', 'repeat', 'vus', 'queueCapacity', 'bookings', 'bookingTps', 'apiAvgMs', 'apiP95Ms', 'joinP95Ms', 'holdAvgMs',
              'holdP95Ms', 'confirmAvgMs', 'confirmP95Ms', 'queueWaitAvgMs', 'queueWaitP95Ms', 'journeyAvgMs', 'journeyP95Ms',
              'http5xxRate', 'http5xx', 'timeouts', 'networkFailures', 'dbConsistent', 'outbox', 'javaCpuAvg', 'k6CpuAvg', 'hostFreeMinMiB']
    labels = ['조건', '반복', 'VU', '정원', '예매 완료', '예매 TPS', 'API 평균(ms)', 'API p95(ms)', '등록 p95(ms)', '선점 평균(ms)', '선점 p95(ms)',
              '확정 평균(ms)', '확정 p95(ms)', '대기 평균(ms)', '대기 p95(ms)', '전체 여정 평균(ms)', '전체 여정 p95(ms)', '5xx 비율', '5xx', '타임아웃',
              '네트워크 오류', 'DB 정합', 'Outbox(유형/상태 건수)', 'Demo JVM CPU 평균', 'k6 CPU 평균', '가용 RAM 최소(MiB)']
    if scenario == 's3':
        fields += ['btsEvents', 'btsDecisions']; labels += ['BTS 저장 이벤트', 'BTS 정책 결정(문맥/조치)']
    write_csv(out / f'{scenario}-compare.csv', fields, records)
    basis = '반복 열이 숫자인 행은 실행별 실제 측정값이고, "평균 (n=…)" 행은 같은 조건 반복 실행의 산술평균이다 (건수 열은 합계). 그래프 막대도 같은 산술평균이다.'
    text = f'### {title}\n\n{caveat}\n\n{basis}\n\n' + markdown(fields, records, labels)
    (out / f'{scenario}-compare.md').write_text(text + '\n', encoding='utf-8')

    # 조건별 응답 시간(ms) — 한 축만 쓴다. 막대 = 반복 평균(aggregate), 점 = 실행별 측정값. TPS·오류율은 표에 둔다.
    picks = dict((key, pick) for key, pick, _, _ in MEASURES)
    metrics = [('등록 p95', picks['joinP95Ms']), ('선점 p95', picks['holdP95Ms']), ('확정 p95', picks['confirmP95Ms']),
               ('API 평균', picks['apiAvgMs']), ('API p95', picks['apiP95Ms'])]
    fig, ax = plt.subplots(figsize=(11, 5.6), dpi=160)
    for ci, condition in enumerate(conditions):
        group = [r for r in selected if r.get('condition') == condition]
        xs = [i + (ci - (len(conditions) - 1) / 2) * 0.36 for i in range(len(metrics))]
        runs = [[pick(r) for r in group if pick(r) is not None] for _, pick in metrics]
        values = [aggregate(found) or 0 for found in runs]
        bars = ax.bar(xs, values, width=0.32, color=[BLUE, ORANGE][ci], label=f'{names[condition]} (n={len(group)})')
        for bar, value, found in zip(bars, values, runs):
            center = bar.get_x() + bar.get_width() / 2
            if len(found) > 1:
                ax.scatter([center] * len(found), found, s=22, color=INK, edgecolors=SURFACE, linewidths=0.8, zorder=3)
            ax.text(center, max(found + [value]), f'{value:.0f}', ha='center', va='bottom', fontsize=10)
    ax.scatter([], [], s=22, color=INK, edgecolors=SURFACE, linewidths=0.8, label='실행별 측정값')
    ax.set_xticks(range(len(metrics))); ax.set_xticklabels([name for name, _ in metrics]); ax.grid(axis='x', visible=False)
    ax.set_title(title + ' — 응답 시간'); ax.set_ylabel('응답 시간 (ms)')
    ax.text(0, 1.02, f'{selected[0]["vus"]} VU · VU당 예매 {selected[0]["iterationsPerVu"]}회 · 막대와 숫자 = 반복 실행 평균', transform=ax.transAxes, color=MUTED, fontsize=10, va='bottom')
    ax.legend(loc='upper center', bbox_to_anchor=(0.5, -0.13), ncol=3, fontsize=10)
    fig.tight_layout(); fig.savefig(out / f'{scenario}-compare.png'); plt.close(fig)
    return text


def main():
    parser = argparse.ArgumentParser(description='perf/run.py 결과로 그래프·표 생성')
    parser.add_argument('folder')
    parser.add_argument('--out', help='산출물을 쓸 디렉터리 (기본: 결과 디렉터리에 덮어쓴다)')
    args = parser.parse_args()
    folder = Path(args.folder).resolve()
    out = Path(args.out).resolve() if args.out else folder
    out.mkdir(parents=True, exist_ok=True)
    results = load(folder / 'results.json') if (folder / 'results.json').exists() else []
    sections = []
    for meta_path in sorted(folder.glob('*/environment.json')):
        meta = load(meta_path)
        if meta.get('scenario') == 's1' and meta.get('status') == 'completed':
            section = s1(meta_path.parent, out / meta_path.parent.name)
            if section:
                sections.append(section)
    for scenario in ('s2', 's3'):
        section = compare(folder, results, scenario, out)
        if section:
            sections.append(section)
    failed = [load(p) for p in sorted(folder.glob('*/environment.json'))]
    failed = [m for m in failed if m.get('status') != 'completed']
    if failed:
        sections.append('### 미측정\n\n' + '\n'.join(f'- {m["label"]}: {m.get("error", "미완료")}' for m in failed))
    (out / 'summary.md').write_text('# #18 k6 대기열 부하 테스트 결과\n\n' + '\n\n'.join(sections) + '\n', encoding='utf-8')
    print('그래프·표 생성: ' + str(out))


if __name__ == '__main__':
    main()
