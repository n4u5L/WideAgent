"""Exact handoff planning for the finite model in web-tensor.md. Python 3.10+."""
import argparse
from collections import Counter, deque
import csv
from functools import cache
from itertools import combinations, product
import json
from math import factorial
from pathlib import Path

DOCS = Path(__file__).resolve().parent
# Suggested active minutes in the existing 24-question exercise, excluding review.
COSTS = (3,) * 8 + (6,) * 8 + (12,) * 5 + (20,) * 3


def bits(mask):
    while mask:
        bit = mask & -mask
        yield bit
        mask ^= bit


def union(masks):
    result = 0
    for mask in masks:
        result |= mask
    return result


def ids(mask):
    return ' '.join(f'{bit.bit_length():02}' for bit in bits(mask)) or '∅'


def parse_ids(text):
    numbers = [int(i) for i in text.replace(',', ' ').split()]
    if not numbers or not all(1 <= n <= len(COSTS) for n in numbers):
        raise ValueError('题号范围为 01 到 24')
    return union(1 << (n - 1) for n in numbers)


def load(path, separate):
    facts = {}
    with path.open(encoding='utf-8', newline='') as f:
        records = csv.DictReader(f, delimiter='\t')
        if records.fieldnames != ['key', 'cases', 'owner', 'probe', 'candidate']:
            raise ValueError('决策表列名与 web-control.tsv 不一致')
        for row in records:
            if None in row or not all(row.values()) or row['key'] in facts:
                raise ValueError(f'无效或重复的决策 {row}')
            facts[row['key']] = parse_ids(row['cases'])
    if separate:
        facts = {f'{key}@{ids(b)}': b for key, mask in facts.items() for b in bits(mask)}
    cases = {1 << i: 0 for i in range(len(COSTS))}
    for d, mask in enumerate(facts.values()):
        for b in bits(mask):
            cases[b] |= 1 << d
    if not all(cases.values()):
        raise ValueError('存在无观察项的题目')
    return facts, cases


def minimal(rows):
    # If A is a subset of B, hitting A already hits B.
    keep = []
    for row in sorted(set(rows), key=lambda x: (x.bit_count(), x)):
        if not any(row & a == a for a in keep):
            keep.append(row)
    return tuple(keep)


def requirements(demands, providers, limit, pinned):
    # Every (limit+1)-subset of a demand needs at least one known coordinate.
    support = {providers[b.bit_length() - 1] for b in bits(pinned)}
    for required in set(demands.values()):
        if (required & ~pinned).bit_count() <= limit:
            continue
        choices = [providers[b.bit_length() - 1] for b in bits(required & ~pinned)]
        for group in combinations(choices, limit + 1):
            support.add(union(group))
    return minimal(support)


def solve(rows, costs):
    """Return feasible subset count, minimum cost, witness, optimum count, cache size."""
    @cache
    def contract(rows):
        if not rows:
            return 1, 0, 0, 1
        allowed = union(rows)
        # Branch on a highly reused question of a smallest clause.
        bit = max(bits(rows[0]), key=lambda b: sum(bool(r & b) for r in rows))
        total = nbest = 0
        best = sum(costs) + 1
        plan = 0
        for take in (False, True):
            if not take and rows[0] == bit:
                continue  # A singleton clause cannot be emptied.
            child = minimal(r & ~bit for r in rows if not (take and r & bit))
            count, cost, selected, ways = contract(child)
            free = allowed & ~bit & ~union(child)
            total += count << free.bit_count()
            if take:
                cost += costs[bit.bit_length() - 1]
                selected |= bit
            # Positive costs imply that a minimum never includes a free question.
            if cost < best:
                best, plan, nbest = cost, selected, ways
            elif cost == best:
                nbest += ways
                plan = min(plan, selected)
        return total, best, plan, nbest

    count, cost, plan, ways = contract(rows)
    count <<= len(costs) - union(rows).bit_count()
    return count, cost, plan, ways, contract.cache_info().currsize


def audit(path):
    """Inspect source ranges in the local, untracked reading exercise without executing it."""
    data = path.read_text(encoding='utf-8').split('<script id="content" type="application/json">', 1)
    if len(data) != 2:
        raise ValueError('缺少题库 JSON')
    exam = json.loads(data[1].split('</script>', 1)[0])
    if [(q['n'], q['min']) for q in exam['qs']] != list(enumerate(COSTS, 1)):
        raise ValueError('题号或预算与内置版本不一致')
    lines, citations, usage = {}, Counter(), Counter()
    for q in exam['qs']:
        own = set()
        for ref in q['refs']:
            name = ref['path']
            p = (DOCS.parent / name).resolve()
            if not p.is_relative_to(DOCS.parent):
                raise ValueError('题库引用超出仓库')
            if name not in lines:
                lines[name] = p.read_text(encoding='utf-8').splitlines()
            a, b = map(int, ref['lines'].split('-'))
            if not 1 <= a <= b:
                raise ValueError(ref['lines'])
            if [a, lines[name][a-1:b]] != exam['code'][ref['snippet']]:
                print(f"原定位内容已变化  Q{q['id']}  {name}  {a}–{b}")
            citations[ref['p']] += 1
            own.update((name, n) for n in range(a, b+1))
        usage.update(own)
    print(f"{exam['versions']}  引用 {citations.total()} {dict(citations)}  文件 {len(lines)}")
    print(f'按原定位逐题去重 {usage.total()} 行，跨题去重 {len(usage)} 行，复用次数分布 {dict(sorted(Counter(usage.values()).items()))}')


def refinement(states, output, next_states):
    """Coarsest partition that predicts output after every future event sequence."""
    classes = {s: output(s) for s in states}
    while True:
        n = len(set(classes.values()))
        yield n
        labels, updated = {}, {}
        for s in states:
            signature = classes[s], tuple(classes[t] for t in next_states(s))
            updated[s] = labels.setdefault(signature, len(labels))
        if len(labels) == n:  # Retaining the old label permits splits but no merges.
            return
        classes = updated


def compare(states, events, expected, step, encode, read, update):
    """Shortest distinguishing trace, or the number of reachable pairs at closure."""
    queue = deque((x, (), x, encode(x)) for x in states)
    seen = set()
    while queue:
        start, path, x, z = queue.popleft()
        if (x, z) in seen:
            continue
        seen.add((x, z))
        if expected(x) != read(z):
            return len(seen), (start, path, expected(x), read(z))
        for i in events:
            queue.append((start, path + (i,), step(x, i), update(z, i)))
    return len(seen), None


def approval():
    """Q23, fixed slots R1,T2,T3,R4,T5. Only the three tool phases vary."""
    slots = (2, 3, 5)
    states = list(product('PWF', repeat=len(slots)))

    def tail(x):
        return max((6-i for i, phase in zip(slots, x) if phase == 'P'), default=0)

    def describe(label, response, queries):
        # One-hot flattening (state | query, answer), exact elimination over F_2.
        columns, pivots, profiles = {}, {}, set()
        for x in states:
            profile = tuple(response(x, i) for i in range(queries))
            profiles.add(profile)
            row = sum(1 << columns.setdefault(pair, len(columns)) for pair in enumerate(profile))
            while row:
                pivot = row.bit_length() - 1
                if pivot not in pivots:
                    pivots[pivot] = row
                    break
                row ^= pivots[pivot]
        print(label, '模二秩', len(pivots), '不同回答向量', len(profiles),
              '最少定长位', (len(profiles) - 1).bit_length())

    describe('卡片可见行数', lambda x, _: max(2, tail(x)), 1)
    describe('文本可见行数', lambda x, _: tail(x), 1)
    describe('按工具查待批', lambda x, i: x[i] == 'P', len(slots))
    describe('按工具查阶段', lambda x, i: x[i], len(slots))
    for x in ('PFW', 'PPW', 'WFW', 'WPW'):
        print(x, '卡片', max(2, tail(x)), '文本', tail(x))

    def resolve(x, i):
        if x[i] != 'P':
            return x
        return x[:i] + ('W',) + x[i+1:]

    def successors(x):
        return (resolve(x, i) for i in range(len(slots)))

    for label, output in [('卡片', lambda x: max(2, tail(x))), ('文本', tail)]:
        sizes = list(refinement(states, output, successors))
        size = sizes[-1]
        stages = ' → '.join(map(str, sizes))
        print(f'{label}行数按后续事件深度细分为 {stages}。'
              f'固定 {size} 个码字，候选 {size**len(states):,}，可用 {factorial(size):,}')

    def pending(x):
        return sum(1 << i for i, status in enumerate(x) if status == 'P')

    def read_mask(mask):
        return max((6-slot for i, slot in enumerate(slots) if mask & (1 << i)), default=0)

    implementations = [
        ('只存最早待批', tail, lambda length: length,
         lambda length, i: 0 if length == 6-slots[i] else length),
        ('待批掩码', pending, read_mask, lambda mask, i: mask & ~(1 << i)),
    ]
    for label, encode, read, update in implementations:
        count, failure = compare(states, range(len(slots)), tail, resolve, encode, read, update)
        if failure:
            start, path, expected, actual = failure
            trace = ' → '.join(f'解决 T{slots[i]}' for i in path)
            print(f'{label}的最短反例为 {"".join(start)} → {trace}，应为 {expected} 行，得到 {actual} 行')
        else:
            print(f'{label}与规范的文本行数一致，闭包 {count} 对、{count * len(slots)} 条转移')


def main():
    ap = argparse.ArgumentParser(description='在可补查的二元判断数限制下，求最省预习成本及全部可行方案数。')
    ap.add_argument('--facts', type=Path, default=DOCS / 'web-control.tsv')
    ap.add_argument('--bits', type=int, help='单次接管允许补查的判断数，默认输出整条曲线')
    ap.add_argument('--pair', action='store_true', help='考虑任意两个任务同时中断')
    ap.add_argument('--separate', action='store_true', help='禁用跨题知识迁移')
    ap.add_argument('--pin', default=0, type=parse_ids, help='这些题的判断须事先全部覆盖，题号用逗号分隔')
    ap.add_argument('--known', default='', help='已独立掌握的判断键，用逗号分隔')
    ap.add_argument('--costs', help='按题号顺序提供 24 个逗号分隔的正整数成本')
    ap.add_argument('--plan', type=parse_ids, help='直接评价指定预习题号，用逗号分隔')
    ap.add_argument('--show', type=parse_ids, help='查看题号对应的状态归属、判别问题与候选答案')
    ap.add_argument('--cuts', action='store_true', help='打印剪枝后每条至少选一题的约束')
    ap.add_argument('--approval', action='store_true', help='计算第 23 题的观察张量和最小动态接口')
    ap.add_argument('--audit', action='store_true', help='另比对本地 HTML 题库和原定位')
    args = ap.parse_args()
    if args.approval:
        return approval()
    if args.audit:
        audit(DOCS.parent / '.reference' / 'WideAgent-Web-Exam.html')
    if args.show:
        with args.facts.open(encoding='utf-8', newline='') as f:
            for row in csv.DictReader(f, delimiter='\t'):
                if parse_ids(row['cases']) & args.show:
                    print(f"{row['key']}  Q{row['cases']}  {row['owner']}\n  {row['probe']}？{row['candidate']}")
        return
    costs = tuple(map(int, args.costs.split(','))) if args.costs else COSTS
    if len(costs) != len(COSTS) or min(costs) <= 0:
        ap.error('需要 24 个正整数成本')
    facts, cases = load(args.facts, args.separate)
    names, providers = tuple(facts), tuple(facts.values())
    known = set(args.known.split(',')) if args.known else set()
    if known - facts.keys():
        ap.error(f'未知判断键 {sorted(known - facts.keys())}')
    prior = union(1 << names.index(key) for key in known)
    cases = {q: ds & ~prior for q, ds in cases.items()}
    pinned = union(cases[b] for b in bits(args.pin))
    demands = dict(cases)
    if args.pair:
        demands.update({i | j: cases[i] | cases[j] for i, j in combinations(cases, 2)})
    print(f'{len(facts)} 个判断，{sum(x.bit_count() for x in providers)} 次使用，已知 {len(known)} 个，{len(demands)} 个中断场景，{1<<len(cases):,} 个预习子集')
    if args.bits is not None and not 0 <= args.bits <= len(facts):
        ap.error('补查数超出范围')
    if args.plan is not None:
        learned = prior | union(cases[b] for b in bits(args.plan))
        gaps = {q: need & ~learned for q, need in demands.items()}
        worst = max(g.bit_count() for g in gaps.values())
        price = sum(costs[b.bit_length()-1] for b in bits(args.plan))
        print(f'成本 {price}，已覆盖 {learned.bit_count()}，须可独立恢复 {union(gaps.values()).bit_count()}，'
              f'单次最多补查 {worst}，未覆盖的必备判断 {(pinned & ~learned).bit_count()}')
        if args.bits is not None:
            print('满足约束' if worst <= args.bits and not (pinned & ~learned) else '不满足约束')
        for q, gap in gaps.items():
            if gap and (not args.pair or gap.bit_count() == worst):
                print(f'Q{ids(q)}  秩 {1 << gap.bit_count()}  ' + ' '.join(names[b.bit_length()-1] for b in bits(gap)))
        return
    max_gap = max(mask.bit_count() for mask in demands.values())
    print('补查上限  最小成本  可行方案  最优方案  约束数  子问题数  一组最优预习题号')
    for b in ([args.bits] if args.bits is not None else range(max_gap + 1)):
        rows = requirements(demands, providers, b, pinned)
        count, cost, plan, ways, visited = solve(rows, costs)
        print(f'{b:>6} {cost:>8} {count:>10} {ways:>7} {len(rows):>7} {visited:>8}   {ids(plan)}')
        if args.cuts:
            print(' ∧ '.join('(' + ids(r).replace(' ', ' ∨ ') + ')' for r in rows) or '无约束')


if __name__ == '__main__':
    try:
        main()
    except (ValueError, OSError) as error:
        raise SystemExit(str(error)) from error
