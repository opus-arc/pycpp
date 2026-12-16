"""Time normal Python calls, including the loop and conversions. No IDE changes."""
import argparse
import importlib
import json
import os
from pathlib import Path
import random
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
import types


def positional(api, data):
    for x in data:
        y = api.gain(x, 0.5)
    return y


def default(api, data):
    for x in data:
        y = api.gain(x)
    return y


def keyword(api, data):
    for x in data:
        y = api.gain(scale=0.5, x=x)
    return y


def build(root, name, cli, inline):
    work = root/name
    pkg = work/'cpp'
    pkg.mkdir(parents=True)
    decl = 'double gain(double x, double scale = 0.5)'
    body = ' { return x * scale; }\n'
    (pkg/'api.hpp').write_text('#pragma once\n' + ('inline '+decl+body if inline else decl+';\n'))
    if not inline:
        (pkg/'api.cpp').write_text('#include "api.hpp"\ndouble gain(double x, double scale)'+body)
    subprocess.run([cli, 'init', '--adopt', '--no-ide', '--python', sys.executable],
                   cwd=work, check=True)
    return importlib.import_module(name+'.cpp')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cli', default=os.getenv('PYCPP_BIN', 'pycpp'))
    parser.add_argument('--baseline', help='optional path to an older pycpp launcher')
    parser.add_argument('--json', type=Path)
    opts = parser.parse_args()

    def launcher(name):
        exe = shutil.which(name)
        if not exe:
            parser.error(f'pycpp executable missing at {name}')
        return os.path.abspath(exe)

    rng = random.Random(2026)
    data = [rng.random() for _ in range(48000)]
    results = dict(python=sys.version, samples=len(data), cases={})
    with tempfile.TemporaryDirectory(prefix='pycpp calls ') as tmp:
        root = Path(tmp)
        (root/'.idea').mkdir()
        sys.path.insert(0, tmp)
        apis = {}
        if opts.baseline:
            apis['baseline'] = build(root, 'before', launcher(opts.baseline), False)
        apis['separate'] = build(root, 'separate', launcher(opts.cli), False)
        apis['inline'] = build(root, 'header', launcher(opts.cli), True)
        for fn in (positional, default, keyword):
            # Each implementation gets its own adaptive Python bytecode.
            loops = {k: types.FunctionType(fn.__code__.replace(), globals()) for k in apis}
            order = list(apis)
            rows = []
            for r in range(-4, 31):
                rng.shuffle(order)
                row = {}
                for k in order:
                    loop, api = loops[k], apis[k]
                    t = time.perf_counter_ns()
                    y = loop(api, data)
                    row[k] = time.perf_counter_ns() - t
                    if y != data[-1] * 0.5:
                        raise RuntimeError(f'{k} {fn.__name__} returned an incorrect value')
                if r >= 0:
                    rows.append(row)
            ns = {k: statistics.median(row[k] for row in rows)/len(data) for k in apis}
            print(fn.__name__, 'ns/call', {k: round(t, 2) for k, t in ns.items()})
            results['cases'][fn.__name__] = dict(median_ns=ns, rows_total_ns=rows)
    if opts.json:
        opts.json.write_text(json.dumps(results, indent=2)+'\n')


if __name__ == '__main__':
    main()
