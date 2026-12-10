#!/usr/bin/env python3
"""Beacon's routing terms: a timing estimate per end point from its logic levels, its path's largest fanout and
whether it crosses an SLR, calibrated on placed or routed builds of a device (V80, KV260).

Beacon (beacon-estimate-timing) counts logic levels the way Vivado does, and its rule of thumb (at most 18 levels at
200 MHz) assumes short nets. On a folded design two things a level count cannot see set the period instead
(b4e at 200 MHz, 11-07: 90 % of each failing path was route, at 6-7 levels):

- fanout: a fold's slot controls (instance index, state pass) address and enable every LUT of a region's stores, nets
  of thousands of pins (the `fanout` column, which counts a memory port's control bit as every pin of the mapped
  memory, beacon/MemoryLoads.h);
- SLR crossings: a path between SLR groups, or inside a group that does not fit its SLR and so spills over a
  boundary, pays a super long line, the clock skew between SLRs and the inter-SLR compensation.

  beacon_terms.py fit <sample.tsv>[=<period ns>] ... -o <calibration.json> [--crossings count|flag]
                      [--clock <pattern>] [--within <cell prefix>] [--beacon-levels-column blevels] [--weighted]
      least squares of placed builds' path delays (requirement minus slack) on levels, log2 fanout and SLR changes:
      one row per path, Vivado's columns (slack, levels, max_fanout or maxfo, slr_changes, and requirement or req
      where the sample has it, else the period given after `=`, else --period-ns). A sample is a path export's
      paths.tsv (db/xilinx_path_export.tcl; --clock keeps one clock's paths, e.g. the kernel clock), or a path
      database's paths/<design>.tsv.gz. Several samples (one per build) fit together, each also scored with the
      others' fit (leave one out), with its largest path delay measured and predicted. The crossing term counts the
      path's SLR changes (`count`, the default: a path through a copy spread over SLRs crosses two or three times;
      y8r1di 11-07: bias -1.89 ns with a flag, -0.45 with the count) or only whether it crosses (`flag`); on a
      single-die device no path crosses and the term stays 0. --beacon-levels-column also fits beacon_level_scale,
      Vivado's levels per Beacon level on the deep paths matched to Beacon screens (beacon_db.py match).
  beacon_terms.py score <screen dir> [--device <name|part>] [--calibration <json>]
                                [--schedule schedule.txt --slr-region <json|v80>] [--period-ns 5.0] [--top N]
      each end point of a Beacon screen (endpoints.csv, instances.csv) estimated in ns and in equivalent levels
      ((ns - intercept) / ns per level); its SLR changes: between SLR groups (foldsim_slr<g>) the groups' distance
      along the SLRs when the floorplan names them (--named), else 1; one more where the end's group exceeds its
      SLR's capacity (--slr-region: group g is the g-th SLR when named; otherwise the largest SLR's), so spills.
      --device takes the terms, region and period of a device profile (calibrations/devices.json); Beacon's levels
      are converted by the terms' beacon_level_scale where they have one. The estimated WNS is the period minus the
      worst estimate.
"""
import argparse, csv, json, math, os, re, sys, collections


def features(levels, fanout, crosses):
    return [1.0, float(levels), math.log2(max(1, fanout)), float(crosses)]


def col(r, *names):
    """The first of `names` the row has a value in (the path export's columns or the older sample's), else None."""
    for n in names:
        v = r.get(n)
        if v not in (None, '', '-'):
            return v
    return None


def sample_rows(spec, a):
    """The rows of a sample `path[=period]` (TSV, or .tsv.gz) on a.clock (fnmatch; any if unset) with both ends
    inside a.within (a cell prefix; any if unset)."""
    import fnmatch, gzip
    path = spec.partition('=')[0]
    for r in csv.DictReader(gzip.open(path, 'rt') if path.endswith('.gz') else open(path), delimiter='\t'):
        if getattr(a, 'clock', None) and not fnmatch.fnmatch(r.get('clock', ''), a.clock):
            continue
        if getattr(a, 'within', None) and not (r.get('s_cell', '').startswith(a.within)
                                               and r.get('e_cell', '').startswith(a.within)):
            continue
        yield r


def rows_of(spec, a, count):
    """(X, y, w) of one sample, `path[=period]`: its rows (sample_rows). Columns: slack, levels (or
    a.levels_column), max_fanout or maxfo (or a.fanout_column), slr_changes, requirement or req, and weight (the
    export's band weight, used by --weighted)."""
    per = spec.partition('=')[2]
    lcol = getattr(a, 'levels_column', None) or 'levels'
    fcols = (a.fanout_column,) if getattr(a, 'fanout_column', None) else ('max_fanout', 'maxfo')
    X, y, w = [], [], []
    for r in sample_rows(spec, a):
        lv, fo, n = col(r, lcol), col(r, *fcols), col(r, 'slr_changes')
        if lv is None or fo is None or n is None:
            continue
        n = int(n)
        X.append(features(float(lv), int(float(fo)), n if count else n > 0))
        req = col(r, 'requirement', 'req')
        req = float(per) if per else float(req) if req is not None else a.period_ns
        y.append(req - float(r['slack']))
        w.append(float(col(r, 'weight') or 1) if getattr(a, 'weighted', False) else 1.0)
    return X, y, w


def solve(X, y, w=None):
    """Least squares (weighted by w) by the normal equations. A term no row exercises (an SLR crossing on a
    single-die device) is left at 0."""
    n = len(X[0])
    w = w or [1.0] * len(X)
    A = [[sum(wt * x[i] * x[j] for x, wt in zip(X, w)) for j in range(n)] for i in range(n)]
    b = [sum(wt * x[i] * t for x, t, wt in zip(X, y, w)) for i in range(n)]
    for c in range(n):
        p = max(range(c, n), key=lambda r: abs(A[r][c]))
        A[c], A[p], b[c], b[p] = A[p], A[c], b[p], b[c]
        if abs(A[c][c]) < 1e-12:
            continue
        for r in range(n):
            if r != c:
                f = A[r][c] / A[c][c]
                A[r] = [u - f * v for u, v in zip(A[r], A[c])]
                b[r] -= f * b[c]
    return [b[i] / A[i][i] if abs(A[i][i]) >= 1e-12 else 0.0 for i in range(n)]


def errors(coef, X, y):
    """r2, rmse and bias (predicted minus measured) of `coef` on (X, y)."""
    pred = [sum(c * x for c, x in zip(coef, xs)) for xs in X]
    res = [t - p for t, p in zip(y, pred)]
    mean = sum(y) / len(y)
    ss = sum((t - mean) ** 2 for t in y)
    return (1 - sum(e * e for e in res) / ss if ss else 0.0, math.sqrt(sum(e * e for e in res) / len(res)),
            -sum(res) / len(res))


def worst(coef, X, y):
    """(measured, predicted) largest path delay of a sample: its WNS is the requirement minus either."""
    pred = [sum(c * x for c, x in zip(coef, xs)) for xs in X]
    return max(y), max(pred)


def fit(a):
    count = a.crossings == 'count'
    samples = {s: rows_of(s, a, count) for s in a.sample}
    for s, (xs, _, _) in samples.items():
        if not xs:
            sys.exit(f'beacon_terms: {s}: no paths (clock {a.clock}, within {a.within})')
    X = [x for xs, _, _ in samples.values() for x in xs]
    y = [t for _, ts, _ in samples.values() for t in ts]
    w = [v for _, _, ws in samples.values() for v in ws]
    coef = solve(X, y, w)
    r2, rmse, _ = errors(coef, X, y)
    sel = ''.join(f', {k} {v}' for k, v in (('clock', a.clock), ('within', a.within),
                                            ('levels', a.levels_column), ('fanout', a.fanout_column)) if v)
    out = {'about': f'fit of {len(X)} paths of {", ".join(a.sample)} (requirement minus slack); crossings {a.crossings}'
                    f'{sel}{", weighted by the sample weight" if a.weighted else ""}',
           'intercept_ns': round(coef[0], 6), 'ns_per_level': round(coef[1], 6), 'ns_per_log2_fanout': round(coef[2], 6),
           'ns_slr_crossing': round(coef[3], 6), 'crossings': a.crossings, 'r2': round(r2, 4), 'rmse_ns': round(rmse, 4),
           'paths': len(X)}
    if a.beacon_levels_column:
        # Vivado's levels per Beacon level on the deep end points (Beacon's at 8 or more), the paths matched to a
        # Beacon screen of the same sources (beacon_db.py match): `score` converts a screen's levels with it before
        # applying terms fitted on Vivado's levels.
        ratios = sorted(float(r['levels']) / float(r[a.beacon_levels_column])
                        for s in a.sample for r in sample_rows(s, a)
                        if col(r, a.beacon_levels_column) is not None and float(r[a.beacon_levels_column]) >= 8
                        and float(r['levels']) > 0)
        if ratios:
            out['beacon_level_scale'] = round(ratios[len(ratios) // 2], 4)
            out['beacon_level_scale_paths'] = len(ratios)
    if len(samples) > 1:
        # Each sample against its own share of the fit and against the others' (leave one out), and its largest path
        # delay (WNS = requirement minus it) measured and predicted by the leave-one-out fit.
        out['samples'] = {}
        for s, (xs, ts, _) in samples.items():
            rest = [k for k in samples if k != s]
            lo = solve([x for k in rest for x in samples[k][0]], [t for k in rest for t in samples[k][1]],
                       [v for k in rest for v in samples[k][2]])
            _, rm, bias = errors(coef, xs, ts)
            _, rm_lo, bias_lo = errors(lo, xs, ts)
            meas, pred = worst(lo, xs, ts)
            out['samples'][s] = dict(paths=len(xs), rmse_ns=round(rm, 3), bias_ns=round(bias, 3),
                                     loo_rmse_ns=round(rm_lo, 3), loo_bias_ns=round(bias_lo, 3),
                                     worst_delay_ns=round(meas, 3), loo_worst_delay_ns=round(pred, 3))
    json.dump(out, open(a.out, 'w'), indent=1)
    print(json.dumps(out, indent=1))


def slr_capacities(path):
    if path == 'v80':
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'calibrations', 'v80_slr.json')
    region = json.load(open(path))
    return [(s['name'], region['margin'] * s['luts'] * region.get('sites_per_lut', 1.0)) for s in region['slrs']]


def score(a):
    if a.device:
        # The device's profile: its terms, region and period, unless given.
        import beacon_devices
        dev = beacon_devices.resolve(a.device)
        if not dev.get('timing'):
            sys.exit(f'beacon_terms: device {dev["name"]} has no routing terms')
        a.calibration = a.calibration or dev['timing']
        a.slr_region = a.slr_region or dev.get('region')
        a.period_ns = a.period_ns or dev['period_ns']
    a.calibration = a.calibration or os.path.join(os.path.dirname(os.path.abspath(__file__)), 'calibrations',
                                                  'v80_timing.json')
    a.period_ns = a.period_ns or 5.0
    cal = json.load(open(a.calibration))
    c0, cl, cf, cx = (cal[k] for k in ('intercept_ns', 'ns_per_level', 'ns_per_log2_fanout', 'ns_slr_crossing'))
    # Terms fitted on Vivado's levels apply to Beacon's converted to Vivado's (beacon_level_scale), where the
    # calibration has the conversion.
    ls = cal.get('beacon_level_scale', 1.0)
    count = cal.get('crossings', 'flag') == 'count'
    group_of_inst = {}
    for r in csv.DictReader(open(os.path.join(a.screen, 'instances.csv'))):
        m = re.match(r'foldsim_slr(\d+)(/|$)', r['instance'])
        group_of_inst[r['id']] = int(m.group(1)) if m else None
    straddles = set()
    if a.schedule and a.slr_region:
        caps = slr_capacities(a.slr_region)
        named = bool(a.named)
        for m in re.finditer(r'^    slr(\d+) \((\d+) sites\)', open(a.schedule).read(), re.M):
            g, sites = int(m.group(1)), int(m.group(2))
            cap = caps[g][1] if named else max(c for _, c in caps)
            if sites > cap:
                straddles.add(g)
        print(f'groups over their SLR\'s capacity ({"named SLRs" if named else "largest SLR"}): '
              f'{sorted(straddles) or "none"}')
    worst = []
    over = 0
    by_unit = collections.Counter()
    n = 0
    for r in csv.DictReader(open(os.path.join(a.screen, 'endpoints.csv'))):
        n += 1
        lv, fo = int(r['levels']), int(r['fanout'] or 0)
        gs, ge = group_of_inst.get(r['start_inst']), group_of_inst.get(r['end_inst'])
        between = gs is not None and ge is not None and gs != ge
        if count:
            # SLR changes: the groups' distance along the SLRs where the floorplan names them, a spill one more.
            crosses = (abs(gs - ge) if a.named else 1) * between + (ge in straddles)
        else:
            crosses = int(between or ge in straddles)
        ns = c0 + cl * ls * lv + cf * math.log2(max(1, fo)) + cx * crosses
        if ns > a.period_ns:
            over += 1
            by_unit[re.sub(r'\[\d+\]', '', r['end']).rsplit('.', 1)[0][:100]] += 1
        worst.append((ns, lv, fo, crosses, r['start'], r['end']))
        if len(worst) > 4 * a.top:
            worst = sorted(worst, reverse=True)[:a.top]
    worst = sorted(worst, reverse=True)[:a.top]
    eq = lambda ns: (ns - c0) / cl
    print(f'{n} end points; calibration {a.calibration}: {c0:.3f} + {cl:.3f}/level + {cf:.3f}/log2 fanout + '
          f'{cx:.3f} ns per SLR {"change" if count else "crossing"} (r2 {cal.get("r2", 0):.2f})'
          f'{f", Beacon levels x {ls}" if ls != 1.0 else ""}')
    print(f'worst estimate {worst[0][0]:.2f} ns ({eq(worst[0][0]):.1f} equivalent levels) against {a.period_ns} ns '
          f'({eq(a.period_ns):.1f} levels): {"MISS" if worst[0][0] > a.period_ns else "fits"}; '
          f'{over} end points over the period; estimated WNS {a.period_ns - worst[0][0]:+.2f} ns '
          f'(rmse {cal.get("rmse_ns", float("nan")):.2f} ns per path)')
    for ns, lv, fo, x, s, e in worst:
        print(f'  {ns:6.2f} ns  {lv:2d} levels  fanout {fo:6d}  {f"cross{x}" if x else "      "}  {s[:70]} -> {e[:90]}')
    if by_unit:
        print('end points over the period by end register:')
        for u, k in by_unit.most_common(12):
            print(f'  {k:7d} {u}')


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest='cmd', required=True)
    f = sub.add_parser('fit')
    f.add_argument('sample', nargs='+', help='<paths.tsv>[=<period ns>], one per build')
    f.add_argument('--crossings', choices=('count', 'flag'), default='count')
    f.add_argument('-o', '--out', required=True)
    f.add_argument('--period-ns', type=float, default=5.0, help='requirement of rows without one')
    f.add_argument('--clock', help='only paths to this clock (fnmatch on the clock column), e.g. the kernel clock')
    f.add_argument('--within', help='only paths with both ends below this cell prefix (s_cell, e_cell)')
    f.add_argument('--levels-column', help='the levels column (default levels: Vivado\'s; blevels: Beacon\'s, '
                   'beacon_db.py match)')
    f.add_argument('--fanout-column', help='the fanout column (default max_fanout or maxfo)')
    f.add_argument('--beacon-levels-column', help='also fit beacon_level_scale: Vivado\'s levels per Beacon level '
                   '(this column, e.g. blevels) on paths at 8 Beacon levels or more')
    f.add_argument('--weighted', action='store_true', help='weigh each path by its sample weight (the export\'s band '
                   'sampling: every k-th end point of a band stands for k)')
    s = sub.add_parser('score')
    s.add_argument('screen')
    s.add_argument('--device', help='a device profile (calibrations/devices.json: name or part number): its terms, '
                   'region and period unless given')
    s.add_argument('--calibration', help='the terms (default: the device\'s, else calibrations/v80_timing.json)')
    s.add_argument('--schedule')
    s.add_argument('--slr-region')
    s.add_argument('--named', action='store_true', help='the floorplan assigns group g to the g-th SLR')
    s.add_argument('--period-ns', type=float, help='default: the device\'s period, else 5.0')
    s.add_argument('--top', type=int, default=15)
    a = ap.parse_args()
    fit(a) if a.cmd == 'fit' else score(a)


if __name__ == '__main__':
    main()
