"""발표(PPT)용 그래프. perf/results의 원본 측정 파일만 읽고 별도 폴더에 쓴다. 기존 PNG·CSV는 건드리지 않는다.

사용: python perf/plot_slides.py [--s1 <S1 결과 폴더>] [--s2 <S2 결과 폴더>] [--out <출력 폴더>]
기본값: 가장 최근의 *-s1-200vu, *-s2-200vu 결과와 perf/results/presentation.
그린 값은 key-numbers.json에, 원본 표(group-wait.csv, results.json)와의 대조 결과는 verification.txt에 남긴다.
"""
import argparse
import csv
import json
from pathlib import Path
import sys

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt
from matplotlib.patches import Rectangle

from plot import aggregate, events, load, percentile

HERE = Path(__file__).resolve().parent
WHITE, INK, MUTED, GRID, NEUTRAL = '#ffffff', '#0b0b0b', '#52514e', '#e4e3df', '#8a8984'
BLUE, ORANGE = '#2a78d6', '#eb6834'          # ALLOW / DELAY 전용
OFF, ON = '#6250d6', '#1baf7a'               # 유입 제어 미적용 / 적용 (사용자 유형 색과 겹치지 않게 다른 색)
COLOR = {'ALLOW': BLUE, 'DELAY': ORANGE}
LABEL = {'ALLOW': '정상(ALLOW)', 'DELAY': '의심(DELAY)'}
PATTERN = {'simul': '동시 진입(0~10초 혼합 도착)', 'delay-first': 'DELAY 선진입(0~2초) 후 정상 사용자 초당 5명 유입'}
plt.rcParams.update({'font.family': 'Malgun Gothic', 'axes.unicode_minus': False, 'figure.facecolor': WHITE, 'axes.facecolor': WHITE,
                     'savefig.facecolor': WHITE, 'axes.edgecolor': GRID, 'axes.labelcolor': MUTED, 'xtick.color': MUTED,
                     'ytick.color': MUTED, 'text.color': INK, 'axes.grid': True, 'grid.color': GRID, 'grid.linewidth': 1.0,
                     'axes.spines.top': False, 'axes.spines.right': False, 'axes.axisbelow': True, 'legend.frameon': False,
                     'font.size': 15, 'axes.labelsize': 15, 'xtick.labelsize': 14, 'ytick.labelsize': 14})
S1_NOTE = 'mock 정책으로 DELAY 대상을 미리 지정한 차등 대기열 동작 검증 (AI 탐지 성능이 아님) · 노트북 1대 · 조건당 1회 실행'
S2_NOTE = ('양쪽 모두 Redis 대기열 API 사용, 차이는 입장 정원(QUEUE_CAPACITY)뿐 — Redis 적용 전후 비교가 아님\n'
           '막대와 숫자 = 반복 2회 평균, 점 = 실행별 측정값 · 노트북 1대에서의 상대 비교')


def frame(title, sub, note, side=False):
    fig = plt.figure(figsize=(12.8, 7.2), dpi=200)
    ax = fig.add_axes([0.085, 0.2, 0.565 if side else 0.885, 0.58])
    fig.text(0.04, 0.95, title, fontsize=24, fontweight='bold', va='top')
    fig.text(0.04, 0.878, sub, fontsize=14.5, color=MUTED, va='top')
    fig.text(0.04, 0.03, note, fontsize=11.5, color=MUTED, va='bottom', linespacing=1.5)
    return fig, ax


def side_panel(fig, blocks):
    """오른쪽 핵심 수치 칸. blocks = [(색, 제목, [줄, ...])]. 색 사각형이 범례를 겸한다."""
    y = 0.775
    for color, head, lines in blocks:
        fig.add_artist(Rectangle((0.69, y - 0.03), 0.013, 0.024, transform=fig.transFigure, color=color))
        fig.text(0.712, y, head, fontsize=15.5, fontweight='bold', va='top')
        y -= 0.05
        for line in lines:
            fig.text(0.712, y, line, fontsize=13.5, va='top'); y -= 0.042
        y -= 0.032


def top_legend(ax, ncol):
    ax.legend(loc='lower right', bbox_to_anchor=(1.0, 1.01), ncol=ncol, fontsize=13.5, handlelength=1.4, columnspacing=1.6, borderaxespad=0)


def load_s1(folder):
    meta = load(folder / 'environment.json')
    wait_ttl, admit_ttl = meta['queueWaitTtlMs'], meta['queueAdmitTtlMs']
    log = events(folder / 'events.jsonl')
    origin = min(e['t'] for e in log)
    users = {}
    for e in sorted(log, key=lambda e: e['t']):
        u = users.setdefault(e['u'], {'user': e['u'], 'group': e['g'], 'track': []})
        t = (e['t'] - origin) / 1000
        if e['ev'] == 'join':      # WAITING의 expiresAt = 등록 시각 + 대기 TTL, ADMITTED의 expiresAt = 입장 시각 + 입장 TTL
            u['status'], u['joinT'] = e['st'], t
            u['join'] = e['exp'] - (wait_ttl if e['st'] == 'WAITING' else admit_ttl)
            if e['st'] == 'WAITING':
                u['track'].append((t, e['pos']))
        elif e['ev'] == 'poll' and e.get('st') == 'WAITING':
            u['track'].append((t, e['pos']))
        elif e['ev'] == 'admit':
            u['admit'], u['admitT'] = e['exp'] - admit_ttl, t
    people = list(users.values())
    if any('join' not in u or 'admit' not in u for u in people):
        raise RuntimeError(f'입장하지 못한 사용자가 있습니다: {folder}')
    for order, u in enumerate(sorted(people, key=lambda u: (u['join'], u['joinT'])), 1):
        u['arrival'] = order
    for order, u in enumerate(sorted(people, key=lambda u: (u['admit'], u['arrival'])), 1):
        u['order'] = order
    for u in people:
        u['wait'] = (u['admit'] - u['join']) / 1000
        positions = [p for _, p in u['track']]
        u['rise'] = max(positions) - positions[0] if positions else None
    with (folder / 'queue-length.csv').open(encoding='utf-8') as file:
        queue = [{'t': (int(r['localMs']) - origin) / 1000, 'waiting': int(r['waiting']), 'delayed': int(r['waitingDelayed']),
                  'admitted': int(r['admitted'])} for r in csv.DictReader(file)]
    return meta, people, queue


def s1_charts(folder, out, numbers, checks):
    meta, people, queue = load_s1(folder)
    tag = f's1-{meta["pattern"]}-{meta["vus"]}vu'
    sub = f'{meta["vus"]} VU · 정원 {meta["queueCapacity"]} · 체류 {meta["dwellSeconds"]:g}초 · {PATTERN[meta["pattern"]]}'
    group = {g: [u for u in people if u['group'] == g] for g in COLOR}
    waited = {g: [u for u in group[g] if u['status'] == 'WAITING'] for g in COLOR}
    instant = {g: len(group[g]) - len(waited[g]) for g in COLOR}
    # 정상 사용자가 대기 중인데 먼저 입장한 대기 DELAY 사용자 수
    inversions = sum(1 for d in waited['DELAY'] if any(a['join'] < d['admit'] < a['admit'] for a in group['ALLOW']))
    stat = {}
    for g in COLOR:
        waits = [u['wait'] for u in group[g]]
        rises = [u['rise'] for u in waited[g]]
        stat[g] = {'users': len(group[g]), 'instantAdmit': instant[g], 'waited': len(waited[g]),
                   'waitAvgS': sum(waits) / len(waits), 'waitP50S': percentile(waits, 50), 'waitP95S': percentile(waits, 95),
                   'admitOrderMin': min(u['order'] for u in group[g]), 'admitOrderMax': max(u['order'] for u in group[g]),
                   'waitedAdmitOrderMin': min((u['order'] for u in waited[g]), default=None),
                   'waitedAdmitOrderMax': max((u['order'] for u in waited[g]), default=None),
                   'usersWithPositionRise': sum(1 for r in rises if r > 0), 'maxPositionRise': max(rises, default=0)}

    # 1) 도착 순서와 실제 입장 순서
    fig, ax = frame('대기 중인 DELAY 사용자는 정상 사용자 뒤에 입장' if inversions == 0 else '도착 순서와 실제 입장 순서', sub, S1_NOTE, side=True)
    limit = len(people) + 5
    ax.plot([0, limit], [0, limit], color=NEUTRAL, linewidth=1.5, linestyle='--', zorder=2)
    for g in COLOR:
        ax.scatter([u['arrival'] for u in group[g]], [u['order'] for u in group[g]], s=58, color=COLOR[g], edgecolors=WHITE, linewidths=1.0, zorder=3)
    ax.set_xlim(0, limit); ax.set_ylim(0, limit)
    ax.set_xlabel('대기열 등록 순서 (번째)'); ax.set_ylabel('실제 입장 순서 (번째)')
    blocks = []
    for g in COLOR:
        s = stat[g]
        lines = [f'대기 {s["waited"]}명: 입장 {s["waitedAdmitOrderMin"]}~{s["waitedAdmitOrderMax"]}번째']
        if s['instantAdmit']:
            first = [u['order'] for u in group[g] if u['status'] != 'WAITING']
            lines.append(f'즉시 입장 {s["instantAdmit"]}명: {min(first)}~{max(first)}번째')
            lines.append('(도착 시 빈 정원이 있었음)')
        blocks.append((COLOR[g], f'{LABEL[g]} {s["users"]}명', lines))
    blocks.append((NEUTRAL, f'우선순위 역전 {inversions}건', ['정상 사용자가 대기 중일 때', '먼저 입장한 대기 DELAY 수', '점선: 등록 순서 = 입장 순서']))
    side_panel(fig, blocks)
    fig.savefig(out / f'{tag}-1-arrival-vs-admission.png'); plt.close(fig)

    # 2) 대표 사용자의 대기 순번 변화 (그룹별 등록 순서 중앙 사용자)
    rep = {g: sorted(waited[g], key=lambda u: u['arrival'])[len(waited[g]) // 2] for g in COLOR}
    rising = stat['DELAY']['usersWithPositionRise']
    fig, ax = frame('정상 사용자가 유입되면 DELAY 사용자의 표시 순번이 증가' if rising and not stat['ALLOW']['usersWithPositionRise']
                    else '대표 사용자의 대기 순번 변화', sub, S1_NOTE + '\n굵은 선 = 그룹별 등록 순서가 중앙인 대기 사용자 1명, 옅은 선 = 나머지 사용자', side=True)
    for g in COLOR:
        for u in waited[g]:
            track = u['track'] + [(u['admitT'], 0)]
            ax.plot([t for t, _ in track], [p for _, p in track], color=COLOR[g], linewidth=0.7, alpha=0.16, zorder=2)
    blocks = []
    for g in COLOR:
        u = rep[g]
        track = u['track'] + [(u['admitT'], 0)]
        ax.plot([t for t, _ in track], [p for _, p in track], color=WHITE, linewidth=6.5, zorder=3)
        ax.plot([t for t, _ in track], [p for _, p in track], color=COLOR[g], linewidth=3.6, zorder=4)
        start, peak = u['track'][0], max(u['track'], key=lambda point: point[1])
        ax.scatter([start[0], peak[0]] if u['rise'] else [start[0]], [start[1], peak[1]] if u['rise'] else [start[1]], s=110,
                   color=COLOR[g], edgecolors=WHITE, linewidths=2, zorder=5)
        lines = [f'등록 시 {start[1]}번 → 최대 {peak[1]}번' if u['rise'] else f'등록 시 {start[1]}번, 증가 없음',
                 f'순번 +{u["rise"]} 증가 ({peak[0]:.0f}초 시점)' if u['rise'] else '폴링마다 감소 또는 유지', f'대기 {u["wait"]:.1f}초 후 입장']
        blocks.append((COLOR[g], f'{LABEL[g]} 대표 1명', lines))
        numbers[f'{tag}.representative.{g}'] = {'user': u['user'], 'arrivalOrder': u['arrival'], 'firstPosition': start[1],
                                                'maxPosition': peak[1], 'rise': u['rise'], 'waitS': round(u['wait'], 2)}
    blocks.append((NEUTRAL, '전체 대기 사용자', [f'순번 증가 DELAY {rising}/{len(waited["DELAY"])}명', f'최대 증가 폭 +{stat["DELAY"]["maxPositionRise"]}',
                                           f'순번 증가 ALLOW {stat["ALLOW"]["usersWithPositionRise"]}/{len(waited["ALLOW"])}명']))
    ax.set_xlim(left=0); ax.set_ylim(bottom=0)
    ax.set_xlabel('첫 도착 이후 경과 시간 (초)'); ax.set_ylabel('표시 순번 (번, 0 = 입장)')
    side_panel(fig, blocks)
    fig.savefig(out / f'{tag}-2-position-representative.png'); plt.close(fig)

    # 3) 일반/후순위 대기열 길이 (Redis ZCARD 1초 표본)
    def peak_of(key):
        top = max(queue, key=lambda row: row[key])
        after = [row['t'] for row in queue[queue.index(top):] if row[key] == 0]
        return top[key], top['t'], after[0] if after else None
    normal, delayed = peak_of('waiting'), peak_of('delayed')
    shrink = sum(1 for a, b in zip(queue, queue[1:]) if b['delayed'] < a['delayed'] and a['waiting'] > 0 and b['waiting'] > 0)
    fig, ax = frame('후순위 대기열은 일반 대기열이 소진된 뒤에 줄어듦' if shrink == 0 else '일반/후순위 대기열 길이 변화',
                    sub + ' · Redis ZCARD 1초 표본', S1_NOTE, side=True)
    t = [row['t'] for row in queue]
    ax.plot(t, [row['admitted'] for row in queue], color=NEUTRAL, linewidth=2.2, zorder=2)
    ax.plot(t, [row['waiting'] for row in queue], color=BLUE, linewidth=3.4, zorder=3)
    ax.plot(t, [row['delayed'] for row in queue], color=ORANGE, linewidth=3.4, zorder=3)
    if normal[2] is not None:
        ax.axvline(normal[2], color=NEUTRAL, linewidth=1.3, linestyle='--', zorder=1)
        ax.text(normal[2], 1.01, f'일반 대기열 소진 {normal[2]:.1f}초', transform=ax.get_xaxis_transform(), ha='center', va='bottom', fontsize=12.5, color=MUTED)
    ax.set_xlim(left=0); ax.set_ylim(bottom=0)
    ax.set_xlabel('첫 도착 이후 경과 시간 (초)'); ax.set_ylabel('인원 (명)')
    side_panel(fig, [(BLUE, '일반 대기열', [f'최대 {normal[0]}명 ({normal[1]:.0f}초 시점)', f'{normal[2]:.1f}초에 소진']),
                     (ORANGE, '후순위 대기열', [f'최대 {delayed[0]}명', f'일반 소진 전 감소 {shrink}회', f'{delayed[2]:.1f}초에 소진']),
                     (NEUTRAL, '입장 중', [f'최대 {max(row["admitted"] for row in queue)}명 (정원 {meta["queueCapacity"]})'])])
    fig.savefig(out / f'{tag}-3-queue-length.png'); plt.close(fig)

    # 4) 사용자 유형별 평균/p50/p95 대기 시간
    note = S1_NOTE + f'\n대기 시간 = 입장 시각 - 등록 시각 (Redis 시계) · 즉시 입장(대기 0초) 포함: ALLOW {instant["ALLOW"]}명, DELAY {instant["DELAY"]}명'
    fig, ax = frame('사용자 유형별 대기 시간', sub, note)
    measures = [('평균', 'waitAvgS'), ('p50', 'waitP50S'), ('p95', 'waitP95S')]
    top = max(stat[g][key] for g in COLOR for _, key in measures)
    for gi, g in enumerate(COLOR):
        xs = [i + (gi - 0.5) * 0.38 for i in range(len(measures))]
        values = [stat[g][key] for _, key in measures]
        ax.bar(xs, values, width=0.34, color=COLOR[g], label=f'{LABEL[g]} {stat[g]["users"]}명', zorder=2)
        for x, value in zip(xs, values):
            ax.text(x, value + top * 0.015, f'{value:.1f}초', ha='center', va='bottom', fontsize=16, fontweight='bold')
    ax.set_xticks(range(len(measures))); ax.set_xticklabels([name for name, _ in measures], fontsize=16, color=INK)
    ax.set_ylim(0, top * 1.14); ax.set_ylabel('대기 시간 (초)'); ax.grid(axis='x', visible=False)
    top_legend(ax, 2)
    fig.savefig(out / f'{tag}-4-wait-by-group.png'); plt.close(fig)

    numbers[tag] = {'inversions': inversions, 'groups': stat,
                    'queue': {'normalMax': normal[0], 'normalMaxAtS': round(normal[1], 1), 'normalDrainS': normal[2] and round(normal[2], 1),
                              'delayedMax': delayed[0], 'delayedDrainS': delayed[2] and round(delayed[2], 1),
                              'delayedDecreasesBeforeNormalDrain': shrink, 'admittedMax': max(row['admitted'] for row in queue)}}
    # 대조: 원본 group-wait.csv (기존 plot.py가 만든 표)
    with (folder / 'group-wait.csv').open(encoding='utf-8-sig') as file:
        for row in csv.DictReader(file):
            s = stat[row['group']]
            for key in ('waitAvgS', 'waitP50S', 'waitP95S'):
                checks.append((f'{tag} {row["group"]} {key}', f'{s[key]:.2f}', row[key]))
            checks.append((f'{tag} {row["group"]} usersWithPositionRise', str(s['usersWithPositionRise']), row['usersWithPositionRise']))
            checks.append((f'{tag} {row["group"]} maxPositionRise', str(s['maxPositionRise']), row['maxPositionRise']))


def load_s2(folder):
    """조건별 실행 값을 k6-summary.json과 events.jsonl에서 직접 읽는다 (results.json은 대조용으로만 쓴다)."""
    runs = []
    for row in load(folder / 'results.json'):
        if row['scenario'] != 's2':
            continue
        path = folder / row['label']      # 조건 폴더 이름 = label (results.json의 folder는 OS별 구분자가 섞여 있어 쓰지 않는다)
        metrics = load(path / 'k6-summary.json')['metrics']
        log = events(path / 'events.jsonl')
        booked = [e for e in log if e['ev'] == 'booked']
        journeys = [e['journeyMs'] for e in booked]
        waits = [e['waitServerMs'] for e in log if e['ev'] == 'admit']
        elapsed = (max(e['t'] for e in booked) - min(e['t'] for e in log if e['ev'] == 'arrive')) / 1000

        def value(name, field):
            return metrics[name]['values'][field]
        runs.append({'condition': row['condition'], 'repeat': row['repeat'], 'vus': row['vus'], 'iterations': row['iterationsPerVu'],
                     'capacity': row['queueCapacity'], 'bookings': len(booked), 'elapsedS': elapsed, 'bookingTps': len(booked) / elapsed,
                     'apiAvgMs': value('api_latency', 'avg'), 'apiP95Ms': value('api_latency', 'p(95)'),
                     'holdP95Ms': value('api_latency{api:hold}', 'p(95)'), 'confirmP95Ms': value('api_latency{api:confirm}', 'p(95)'),
                     'queueWaitAvgMs': sum(waits) / len(waits), 'journeyAvgMs': sum(journeys) / len(journeys),
                     'journeyP95Ms': percentile(journeys, 95), 'stored': row})
    return runs


def paired_bars(ax, groups, runs, scale, fmt, delta=True):
    """groups = [(이름, 필드)]. 막대 = 반복 평균(aggregate), 점 = 실행별 측정값."""
    conditions = [('control-off', '유입 제어 미적용', OFF), ('control-on', '유입 제어 적용', ON)]
    found = {c: [[r[key] * scale for r in runs if r['condition'] == c] for _, key in groups] for c, _, _ in conditions}
    means = {c: [aggregate(values) for values in found[c]] for c in found}
    top = max(max(values) for c in found for values in found[c])
    for ci, (c, name, color) in enumerate(conditions):
        capacity = next(r['capacity'] for r in runs if r['condition'] == c)
        xs = [i + (ci - 0.5) * 0.4 for i in range(len(groups))]
        ax.bar(xs, means[c], width=0.36, color=color, label=f'{name} (정원 {capacity:,})', zorder=2)
        for x, mean, values in zip(xs, means[c], found[c]):
            ax.scatter([x] * len(values), values, s=75, color=INK, edgecolors=WHITE, linewidths=1.6, zorder=3)
            ax.text(x, max(values) + top * 0.02, fmt(mean), ha='center', va='bottom', fontsize=16, fontweight='bold')
    if delta:
        for i in range(len(groups)):
            off, on = means['control-off'][i], means['control-on'][i]
            if off:
                high = max(found['control-off'][i] + found['control-on'][i])
                ax.text(i, high + top * 0.105, f'{(on / off - 1) * 100:+.1f}%', ha='center', va='bottom', fontsize=14.5, color=MUTED)
    ax.scatter([], [], s=75, color=INK, edgecolors=WHITE, linewidths=1.6, label='실행별 측정값')
    ax.set_xticks(range(len(groups))); ax.set_xticklabels([name for name, _ in groups], fontsize=16, color=INK)
    ax.set_xlim(-0.6, len(groups) - 0.4); ax.set_ylim(0, top * 1.24); ax.grid(axis='x', visible=False)
    top_legend(ax, 3)
    return means


def s2_charts(folder, out, numbers, checks):
    runs = load_s2(folder)
    first = runs[0]
    tag = f's2-{first["vus"]}vu'
    sub = f'{first["vus"]} VU · VU당 예매 {first["iterations"]}회 (조건당 {first["vus"] * first["iterations"]}건) · 조건당 반복 {sum(1 for r in runs if r["condition"] == first["condition"])}회'
    summary = {}

    fig, ax = frame('유입 제어를 적용하면 API 응답 시간이 감소', sub, S2_NOTE)
    means = paired_bars(ax, [('API 평균', 'apiAvgMs'), ('API p95', 'apiP95Ms'), ('좌석 선점 p95', 'holdP95Ms'), ('예매 확정 p95', 'confirmP95Ms')],
                        runs, 1, lambda v: f'{v:,.0f}')
    ax.set_ylabel('응답 시간 (ms)')
    for key, i in (('apiAvgMs', 0), ('apiP95Ms', 1), ('holdP95Ms', 2), ('confirmP95Ms', 3)):
        summary[key] = {c: means[c][i] for c in means}
    fig.savefig(out / f'{tag}-5-api-latency.png'); plt.close(fig)

    fig, ax = frame('유입 제어를 적용하면 예매 TPS가 감소', sub, S2_NOTE + ' · TPS = 예매 완료 건수 ÷ (첫 도착 ~ 마지막 예매 완료)')
    means = paired_bars(ax, [('예매 TPS', 'bookingTps')], runs, 1, lambda v: f'{v:.2f}건/초')
    ax.set_ylabel('예매 처리량 (건/초)'); ax.set_xlim(-1.3, 1.3)
    summary['bookingTps'] = {c: means[c][0] for c in means}
    fig.savefig(out / f'{tag}-6-booking-tps.png'); plt.close(fig)

    fig, ax = frame('유입 제어를 적용하면 전체 예매 여정 시간이 증가', sub, S2_NOTE + ' · 여정 = 도착 ~ 예매 확정 응답 (대기열 대기 포함)')
    means = paired_bars(ax, [('대기열 대기 평균', 'queueWaitAvgMs'), ('전체 여정 평균', 'journeyAvgMs'), ('전체 여정 p95', 'journeyP95Ms')],
                        runs, 0.001, lambda v: f'{v:.2f}초')
    ax.set_ylabel('시간 (초)')
    for key, i in (('queueWaitAvgMs', 0), ('journeyAvgMs', 1), ('journeyP95Ms', 2)):
        summary[key] = {c: means[c][i] * 1000 for c in means}
    fig.savefig(out / f'{tag}-7-journey-time.png'); plt.close(fig)

    summary['elapsedS'] = {c: aggregate([r['elapsedS'] for r in runs if r['condition'] == c]) for c in ('control-off', 'control-on')}
    for key, value in summary.items():
        value['changePercent'] = (value['control-on'] / value['control-off'] - 1) * 100 if value['control-off'] else None
    numbers[tag] = {'aggregate': '조건별 반복 실행의 산술평균', 'means': summary,
                    'runs': [{k: v for k, v in r.items() if k != 'stored'} for r in runs]}
    # 대조: results.json(실행기가 저장한 값)과 원본에서 다시 읽은 값
    for r in runs:
        stored, label = r['stored'], f'{tag} {r["condition"]} run{r["repeat"]}'
        for key, old in (('bookingTps', stored['bookingTps']), ('apiAvgMs', stored['apiAvgMs']), ('apiP95Ms', stored['apiP95Ms']),
                         ('holdP95Ms', stored['apis']['hold']['p95Ms']), ('confirmP95Ms', stored['apis']['confirm']['p95Ms']),
                         ('queueWaitAvgMs', stored['queueWaitServerAvgMs']), ('journeyAvgMs', stored['journeyAvgMs']),
                         ('journeyP95Ms', stored['journeyP95Ms'])):
            checks.append((f'{label} {key}', f'{r[key]:.1f}', f'{old:.1f}'))
        checks.append((f'{label} bookings', str(r['bookings']), str(stored['db']['bookings'])))


def latest(pattern):
    found = sorted((HERE / 'results').glob(pattern))
    if not found:
        raise SystemExit(f'결과 폴더가 없습니다: perf/results/{pattern}')
    return found[-1]


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    parser = argparse.ArgumentParser(description='발표용 그래프 생성 (원본은 읽기만 한다)')
    parser.add_argument('--s1'); parser.add_argument('--s2'); parser.add_argument('--out')
    args = parser.parse_args()
    s1_folder = Path(args.s1).resolve() if args.s1 else latest('*-s1-200vu')
    s2_folder = Path(args.s2).resolve() if args.s2 else latest('*-s2-200vu')
    out = Path(args.out).resolve() if args.out else HERE / 'results' / 'presentation'
    if out in (s1_folder, s2_folder) or s1_folder in out.parents or s2_folder in out.parents:
        raise SystemExit('출력 폴더는 원본 결과 폴더 밖이어야 합니다.')
    out.mkdir(parents=True, exist_ok=True)
    numbers, checks = {'sources': {'s1': s1_folder.name, 's2': s2_folder.name}}, []
    for meta_path in sorted(s1_folder.glob('*/environment.json')):
        if load(meta_path).get('status') == 'completed':
            s1_charts(meta_path.parent, out, numbers, checks)
    s2_charts(s2_folder, out, numbers, checks)
    (out / 'key-numbers.json').write_text(json.dumps(numbers, ensure_ascii=False, indent=2), encoding='utf-8')
    def same(new, old):      # 표는 반올림한 문자열이다. 합산 순서에 따른 마지막 자리 반올림 차이(0.1 이하)는 같은 값으로 본다.
        try:
            return new == old or abs(float(new) - float(old)) <= 0.1 + 1e-9
        except ValueError:
            return False
    failed = [c for c in checks if not same(c[1], c[2])]
    lines = [f'{"OK  " if same(new, old) else "DIFF"} {name}: 그래프 {new} / 원본 표 {old}' for name, new, old in checks]
    lines.append(f'\n대조 {len(checks)}건 중 불일치 {len(failed)}건')
    (out / 'verification.txt').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    print(lines[-1].strip()); print('발표용 그래프: ' + str(out))
    if failed:
        sys.exit(1)


if __name__ == '__main__':
    main()
