"""One numerical sweep per fresh Python process. Build time is excluded."""
import argparse
import json
from pathlib import Path
import random
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter_ns

HEADER = """#pragma once
#include <chrono>
#include <numeric>
#include <utility>
#include <vector>
using Row = std::vector<double>;
using Score = double (*)(const Row&);
inline double total(const Row& x) { return std::accumulate(x.begin(), x.end(), 0.0); }
inline double cost(const Row& x) { return total(x); }
inline int cost(int x) { return x; }
inline bool direct(Score f) { return f == static_cast<Score>(cost); }
inline Row sweep(Score f, Row x) {
    Row result(x.size());
    for (size_t i = 0; i < x.size(); ++i) {
        x[i] += 1;
        double high = f(x);
        x[i] -= 2;
        result[i] = (high - f(x)) / 2;
        x[i] += 1;
    }
    return result;
}
inline std::pair<Row, double> timed(Row x) {
    using Clock = std::chrono::steady_clock;
    auto start = Clock::now();
    auto out = sweep(total, std::move(x));
    auto ms = std::chrono::duration<double, std::milli>(Clock::now() - start).count();
    return {std::move(out), ms};
}
"""

WORKER = """
import json, resource, sys
from time import perf_counter_ns
import cpp
mode, n = sys.argv[1], int(sys.argv[2])
row = [float(i % 13) for i in range(n)]
f = {'python': lambda values: sum(values), 'native': cpp.cost,
     'constant': lambda values: 0., 'internal': None}[mode]
direct = cpp.direct(f) if f else True
start = perf_counter_ns()
if f:
    out = cpp.sweep(f, row)
    internal = None
else:
    out, internal = cpp.timed(row)
ms = (perf_counter_ns()-start)/1e6
assert out == [0.0 if mode == 'constant' else 1.0]*n
print(json.dumps(dict(call_ms=ms, cpp_ms=internal, direct=direct,
                      peak_rss_bytes=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss)))
"""


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--cli', default='pycpp')
    p.add_argument('--sizes', nargs='+', type=int, default=[16, 128, 1024])
    p.add_argument('--runs', type=int, default=7)
    args = p.parse_args()
    with tempfile.TemporaryDirectory(prefix='pycpp callbacks ') as temp:
        root = Path(temp)
        pkg = root/'cpp'
        pkg.mkdir()
        (pkg/'api.hpp').write_text(HEADER)
        subprocess.run([args.cli, 'init', '--adopt', '--no-ide', '--python', sys.executable],
                       cwd=root, check=True, stdout=sys.stderr)
        subprocess.run([sys.executable, '-B', '-c', 'import cpp'], cwd=root, check=True)
        results = {(n, mode): [] for n in args.sizes for mode in ('internal', 'constant', 'python', 'native')}
        order = list(results)*args.runs
        random.Random(42).shuffle(order)
        for n, mode in order:
            start = perf_counter_ns()
            raw = subprocess.check_output([sys.executable, '-B', '-c', WORKER, mode, str(n)], cwd=root)
            elapsed = (perf_counter_ns() - start)/1e6
            results[n, mode].append(dict(json.loads(raw), process_ms=elapsed))
        for (n, mode), samples in results.items():
            stats = {k: median(s[k] for s in samples) for k, v in samples[0].items()
                     if v is not None and k != 'direct'}
            stats['direct'] = all(s['direct'] for s in samples)
            print(json.dumps(dict(size=n, mode=mode, runs=args.runs, **stats)))


if __name__ == '__main__':
    main()
