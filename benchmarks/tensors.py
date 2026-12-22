"""Time one CPU call per sample. Run with --baseline /path/to/older/pycpp for an A/B."""
import argparse
import importlib
import json
from pathlib import Path
from statistics import median
import subprocess
import sys
import tempfile
from time import perf_counter_ns

import numpy as np

COMMON = r'''#pragma once
#include "tools/pycpp.hpp"
#include <cmath>
#include <numeric>
using V = std::vector<float>;
using Result = std::tuple<V,V,V>;
inline int64_t tokens(const std::vector<int>& x) {
    return std::accumulate(x.begin(), x.end(), int64_t{0});
}
inline double column(const std::vector<V>& x) {
    double out = 0;
    for (auto& row : x) out += row.at(0);
    return out;
}
inline V scores(V x) {
    for (auto& a : x) a *= .25f;
    return x;
}
#include "kernel.hpp"
inline Result step(V w, V m, V v, const V& g) {
    if (m.size()!=w.size() || v.size()!=w.size() || g.size()!=w.size())
        throw std::invalid_argument("incompatible state");
    update(w.size(), w.data(), m.data(), v.data(), g.data());
    return {std::move(w), std::move(m), std::move(v)};
}
'''
KERNEL = r'''// First AdamW step from zero moments. Both bindings run this same kernel.
inline void update(size_t n, float* w, float* m, float* v, const float* g) {
    for (size_t i = 0; i < n; ++i) {
        m[i] = .9f*m[i] + .1f*g[i];
        v[i] = .999f*v[i] + .001f*g[i]*g[i];
        w[i] -= .001f * ((m[i]/.1f) / (std::sqrt(v[i]/.001f) + 1e-8f) + .01f*w[i]);
    }
}
'''
TENSORS = r'''
using Read = pycpp::TensorView<const float,1>;
using Write = pycpp::TensorView<float,1>;
inline pycpp::Tensor<float,1> score_tensor(Read x) {
    pycpp::Tensor<float,1> out(x.shape());
    for (size_t i = 0; i < out.size(); ++i) out.data()[i] = x(i)*.25f;
    return out;
}
inline void step_in_place(Write w, Write m, Write v, Read g) {
    if (w.shape()!=m.shape() || w.shape()!=v.shape() || w.shape()!=g.shape() ||
        !w.is_contiguous() || !m.is_contiguous() || !v.is_contiguous() || !g.is_contiguous())
        throw std::invalid_argument("expected matching contiguous buffers");
    pycpp::gil_scoped_release release;
    update(w.size(), w.data(), m.data(), v.data(), g.data());
}
'''


def build(root, name, cli, tensors):
    folder = root/name
    pkg = folder/'cpp'
    pkg.mkdir(parents=True)
    (folder/'.idea').mkdir()
    (pkg/'api.hpp').write_text(COMMON + (TENSORS if tensors else ''))
    (pkg/'kernel.hpp').write_text(KERNEL)
    subprocess.run([cli, 'init', '--adopt', '--no-ide', '--python', sys.executable],
                   cwd=folder, check=True, stdout=subprocess.DEVNULL)
    return importlib.import_module(name+'.cpp')


def measure(before, after, rounds):
    n = 512 * 512
    ids = np.arange(n*2, dtype='i') % 32000
    g = np.linspace(-.7, .7, n, dtype='f')
    rows = g.reshape(512,512).T
    w, m, v = np.ones_like(g), np.zeros_like(g), np.zeros_like(g)
    state = (w, m, v, g)
    expected = (1 - .001 * (g / (np.abs(g) + 1e-8) + .01), .1*g, .001*g*g)
    result = {}
    cases = [
        ('tokens-contiguous', before.tokens, after.tokens, (ids,), int(ids.sum())),
        ('tokens-strided', before.tokens, after.tokens, (ids[::2],), int(ids[::2].sum())),
        ('transposed-rows', before.column, after.column, (rows,), rows[:,0].sum(dtype='d')),
        ('scores-vector-vs-tensor', before.scores, after.score_tensor, (g,), g*.25),
        ('adamw-vector-vs-in-place', before.step, after.step_in_place, state, expected),
    ]
    for label, a, b, args, ref in cases:
        samples = [[], []]
        for i in range(rounds + 2):
            for pos in ((1,0) if i % 2 else (0,1)):
                if args is state:
                    w.fill(1)
                    m.fill(0)
                    v.fill(0)
                call = (a,b)[pos]
                start = perf_counter_ns()
                out = call(*args)
                dt = perf_counter_ns() - start
                if i >= 2:
                    samples[pos].append(dt)
                if args is state:
                    if pos:
                        assert out is None
                        out = state[:3]
                    for actual, target in zip(out, ref, strict=True):
                        np.testing.assert_allclose(actual, target, rtol=2e-6, atol=1e-8)
                else:
                    np.testing.assert_array_equal(out, ref)
                del out
        times = [median(s)/1e6 for s in samples]
        result[label] = dict(median_ms=times, speedup=times[0]/times[1], raw_ns=samples)
        print(f'{label:28} {times[0]:9.4f} -> {times[1]:9.4f} ms   {times[0]/times[1]:6.2f}x')
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cli', default='pycpp')
    parser.add_argument('--baseline')
    parser.add_argument('--rounds', type=int, default=15)
    parser.add_argument('--json', type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='pycpp tensors ') as temp:
        sys.path.insert(0, temp)
        new = build(Path(temp), 'tensor_candidate', args.cli, True)
        old = build(Path(temp), 'tensor_baseline', args.baseline, False) if args.baseline else new
        data = measure(old, new, args.rounds)
        if args.json:
            args.json.write_text(json.dumps(dict(python=sys.version, numpy=np.__version__,
                                                results=data), indent=2))


if __name__ == '__main__':
    main()
