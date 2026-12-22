"""Time native class construction, direct members and checked node references."""
import argparse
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
from timeit import Timer

HEADER = """#pragma once
#include "node.hpp"
#include <unordered_map>
class Linklist {
    std::unordered_map<int, Node> nodes{{1, {1, 12}}, {2, {2, 15}}};
public:
    [[clang::annotate("pycpp:lookup")]]
    Node* node(int key) {
        auto it = nodes.find(key);
        return it == nodes.end() ? nullptr : &it->second;
    }
    Node* first() { return &nodes.at(1); }
    int read(const Node* n) const { return n->value; }
    int sum(Node* a, Node* b) const { return a->value + b->value; }
};
class Owner {
    Linklist list;
public:
    Linklist* view() { return &list; }
};
class Point {
    int x, y;
public:
    Point(int a, int b) : x(a), y(b) {}
    int value() { return x+y; }
};
"""


def build(root, name, cli):
    work = root/name
    pkg = work/'cpp'
    pkg.mkdir(parents=True)
    (work/'.idea').mkdir()
    (pkg/'node.hpp').write_text('struct Node { int key; int value; };\n')
    (pkg/'api.hpp').write_text(HEADER)
    subprocess.run([cli, 'init', '--adopt', '--no-ide', '--python', sys.executable],
                   cwd=work, check=True)
    return importlib.import_module(name+'.cpp')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cli', default=os.getenv('PYCPP_BIN', 'pycpp'))
    parser.add_argument('--baseline', required=True)
    parser.add_argument('--size', type=int, default=100000)
    parser.add_argument('--rounds', type=int, default=21)
    parser.add_argument('--json', type=Path)
    args = parser.parse_args()
    if min(args.size, args.rounds) < 1:
        parser.error('size and rounds must be positive')
    rng = random.Random(2026)
    report = dict(python=sys.version, size=args.size, cases={})
    with tempfile.TemporaryDirectory(prefix='pycpp objects ') as tmp:
        sys.path.insert(0, tmp)
        envs = {}
        for name, exe in [('before', args.baseline), ('after', args.cli)]:
            cli = shutil.which(exe)
            if not cli:
                parser.error(f'cannot find {exe}')
            api = build(Path(tmp), name, os.path.abspath(cli))
            owner = api.Owner()
            obj = owner.view()
            a, b = obj.node(1), obj.node(2)
            if (api.Point(5, 7).value(), owner.view().read(a), a.key, obj.first().key,
                    obj.read(a), obj.sum(a, b), obj.read(obj.first())) != (12, 12, 1, 1, 12, 27, 12):
                raise RuntimeError(f'{name} failed the object checks')
            envs[name] = dict(api=api, owner=owner, obj=obj, a=a, b=b)
        for expr in ('api.Point(5, 7)', 'owner.view()', 'obj.node(1)', 'obj.first()',
                     'obj.read(a)', 'obj.sum(a, b)', 'obj.read(obj.first())'):
            # Give each extension its own adaptive bytecode and identical arguments.
            timers = {k: Timer(expr, timer=perf_counter_ns, globals=env) for k, env in envs.items()}
            rows = []
            order = list(envs)
            for _ in range(args.rounds+3):
                rng.shuffle(order)
                row = {}
                for name in order:
                    row[name] = timers[name].timeit(args.size)
                rows.append(row)
            ns = {k: median(r[k] for r in rows[3:])/args.size for k in envs}
            report['cases'][expr] = dict(median_ns=ns, rows_total_ns=rows[3:])
            print(expr, 'ns', ns)
    if args.json:
        args.json.write_text(json.dumps(report, indent=2)+'\n')


if __name__ == '__main__':
    main()
