"""Measure one call per sample, with input creation and result checks outside the timer."""
import argparse
from array import array
import importlib
import json
import os
from pathlib import Path
import random
import shutil
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter_ns

HEADER = """#pragma once
#include "tools/pycpp.hpp"
#include <map>
#include <string>
#include <utility>
#include <vector>
using Tokens = std::vector<int>;
using Rows = std::vector<Tokens>;
using Merges = std::map<std::pair<int, int>, int>;
using Words = std::vector<std::string>;
long long total(const Tokens& ids);
double weights(const std::vector<double>& data);
long long nested(const Rows& docs);
long long lookup(const Merges& data);
Tokens echo(Tokens ids);
using Handles = std::vector<pycpp::Int>;
Handles preserve(Handles items);
long long pairs(const std::vector<std::pair<int, int>>& items);
class Model {
    Tokens tokens;
    Merges merges;
    Words words;
public:
    Model(Tokens ids, Merges rules, Words labels);
    const Tokens& result() const;
    const Merges& rules() const;
    const Words& labels() const;
};
"""
SOURCE = """#include "api.hpp"
#include <numeric>
long long total(const Tokens& ids) { return std::accumulate(ids.begin(), ids.end(), 0LL); }
double weights(const std::vector<double>& data) { return std::accumulate(data.begin(), data.end(), 0.); }
long long nested(const Rows& docs) {
    long long result = 0;
    for (const auto& row : docs) result += total(row);
    return result;
}
long long lookup(const Merges& data) {
    long long result = 0;
    for (const auto& item : data) result += item.second;
    return result;
}
Tokens echo(Tokens ids) { return ids; }
Handles preserve(Handles items) { return items; }
long long pairs(const std::vector<std::pair<int, int>>& items) {
    long long total = 0;
    for (auto item : items) total += item.second;
    return total;
}
Model::Model(Tokens ids, Merges rules, Words labels)
    : tokens(std::move(ids)), merges(std::move(rules)), words(std::move(labels)) {}
const Tokens& Model::result() const { return tokens; }
const Merges& Model::rules() const { return merges; }
const Words& Model::labels() const { return words; }
"""


def build(root, name, cli, std):
    work = root/name
    pkg = work/'cpp'
    pkg.mkdir(parents=True)
    (work/'.idea').mkdir()
    (pkg/'api.hpp').write_text(HEADER)
    (pkg/'api.cpp').write_text(SOURCE)
    subprocess.run([cli, 'init', '--adopt', '--no-ide', '--python', sys.executable,
                    '--std', std], cwd=work, check=True)
    return importlib.import_module(name+'.cpp')


def cases(apis, n):
    ids = [i % 32000 for i in range(n)]
    small = [i % 256 for i in range(n)]
    data = [i * 0.25 for i in range(n)]
    docs = [ids[i:i+256] for i in range(0, n, 256)]
    rules = {(i // 256, i % 256): 32000 + i for i in range(max(1, n // 16))}
    words = [f'long-string-outside-small-string-storage-{i}' for i in range(len(rules))]
    models = {k: a.Model(ids, rules, words) for k, a in apis.items()}
    tiny = {k: a.Model(small, {}, []) for k, a in apis.items()}
    yield 'in/list-int', apis, 'total', (ids,), sum(ids)
    yield 'in/tuple-int', apis, 'total', (tuple(ids),), sum(ids)
    yield 'in/list-float', apis, 'weights', (data,), sum(data)
    yield 'in/nested', apis, 'nested', (docs,), sum(ids)
    yield 'in/pairs', apis, 'pairs', (list(rules),), sum(k[1] for k in rules)
    yield 'in/map', apis, 'lookup', (rules,), sum(rules.values())
    yield 'in/array-i', apis, 'total', (array('i', ids),), sum(ids)
    yield 'in/view-d', apis, 'weights', (memoryview(array('d', data)),), sum(data)
    yield 'out/ids', models, 'result', (), ids
    yield 'out/bytes-as-ints', tiny, 'result', (), small
    yield 'out/map', models, 'rules', (), rules
    yield 'out/strings', models, 'labels', (), words
    yield 'roundtrip/handles', apis, 'preserve', (ids,), ids
    yield 'roundtrip/list-int', apis, 'echo', (ids,), ids
    try:
        import numpy as np
    except ImportError:
        return
    yield 'in/numpy-i32', apis, 'total', (np.array(ids, dtype=np.int32),), sum(ids)
    yield 'in/numpy-i64', apis, 'total', (np.array(ids, dtype=np.int64),), sum(ids)
    yield 'in/numpy-f32', apis, 'weights', (np.array(data, dtype=np.float32),), sum(data)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cli', default=os.getenv('PYCPP_BIN', 'pycpp'))
    parser.add_argument('--baseline', help='launcher of the previous build')
    parser.add_argument('--size', type=int, default=262144)
    parser.add_argument('--rounds', type=int, default=11)
    parser.add_argument('--std', choices=('17', '20'), default='20')
    parser.add_argument('--json', type=Path)
    args = parser.parse_args()
    if args.size < 1 or args.rounds < 1:
        parser.error('size and rounds must be positive')
    launchers = {'before': args.baseline} if args.baseline else {}
    launchers['after'] = args.cli
    rng = random.Random(2026)
    results = dict(python=sys.version, size=args.size, std=args.std, cases={})
    with tempfile.TemporaryDirectory(prefix='pycpp bulk ') as tmp:
        sys.path.insert(0, tmp)
        apis = {}
        for name, exe in launchers.items():
            cli = shutil.which(exe)
            if not cli:
                parser.error(f'cannot find {exe}')
            apis[name] = build(Path(tmp), name, os.path.abspath(cli), args.std)
        for label, owners, method, params, expected in cases(apis, args.size):
            order = list(apis)
            rows = []
            for _ in range(2 + args.rounds):
                rng.shuffle(order)
                row = {}
                for name in order:
                    fn = getattr(owners[name], method)
                    start = perf_counter_ns()
                    actual = fn(*params)
                    row[name] = perf_counter_ns() - start
                    if actual != expected:
                        raise ValueError(f'incorrect {label} result for {name}')
                    if method == 'preserve' and any(x is not y for x, y in zip(actual, expected)):
                        raise ValueError(f'{name} failed to preserve integer identity')
                    del actual
                rows.append(row)
            ns = {k: median(row[k] for row in rows[2:]) for k in apis}
            results['cases'][label] = dict(median_ns=ns, first_ns=rows[0], samples_ns=rows[2:])
            print(label, 'ms', {k: round(t / 1e6, 4) for k, t in ns.items()})
    if args.json:
        args.json.write_text(json.dumps(results, indent=2)+'\n')


if __name__ == '__main__':
    main()
