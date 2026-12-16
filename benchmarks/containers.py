"""Compare a native module's List and Dict against Python's builtins.

Run from the sample project, e.g. python -m benchmarks.containers --quick.
Timings include Python iteration and assignment. No empty-loop subtraction.
"""
import argparse
import gc
import importlib
import json
import platform
import random
import statistics
import sys
from pathlib import Path
from time import perf_counter_ns
from types import FunctionType

LIMIT = 1.30
WARMUPS = 3


def read(obj, keys, value):
    for key in keys:
        result = obj[key]
    return result


def write(obj, keys, value):
    for key in keys:
        obj[key] = value


def append(obj, values, value):
    for item in values:
        obj.append(item)


def pop(obj, keys, value):
    for _ in keys:
        result = obj.pop()
    return result


def length(obj, keys, value):
    for _ in keys:
        result = len(obj)
    return result


def cases(n, rng):
    indices = list(range(n))
    keys = list(range(1_000_000, 1_000_000 + n))
    shuffled = indices.copy()
    rng.shuffle(shuffled)
    same = [keys[i] for i in shuffled]
    equal = [k + 1 - 1 for k in same]
    if any(a is b for a, b in zip(same, equal)):
        raise RuntimeError("Cannot create distinct integer keys")
    values = list(range(10_000_000, 10_000_000 + n))
    # All inputs are precomputed. The two containers get identical object references.
    yield list, indices, values, [
        ("read_seq", read, indices),
        ("read_random", read, shuffled),
        ("set_random", write, shuffled),
        ("append", append, values),
        ("pop_tail", pop, indices),
        ("len", length, indices),
    ]
    yield dict, keys, values, [
        ("read_random", read, same),
        ("read_equal_keys", read, equal),
        ("insert_random", write, same),
        ("update_random", write, same),
        ("len", length, indices),
    ]


def require(ok, label):
    if not ok:
        raise AssertionError(f"Incorrect result in {label}")


def compare(base, factory, keys, values, case, rounds, rng):
    name, op, order = case
    label = f"{base.__name__}.{name}"
    n = len(keys)
    replacement = 500_000_000
    # Separate code objects give each type its own adaptive inline caches.
    loops = [FunctionType(op.__code__.replace(), op.__globals__) for _ in range(2)]

    def make(cls):
        obj = cls()
        if op is not append and name != "insert_random":
            if base is list:
                for item in values:
                    obj.append(item)
            else:
                for key, item in zip(keys, values):
                    obj[key] = item
        return obj

    if op is pop:
        check = make(factory)
        for expected in reversed(values):
            require(check.pop() == expected, label)
        require(len(check) == 0, label)

    # Randomize which type goes first, balancing both orders across timed pairs.
    first = [i % 2 for i in range(rounds)]
    rng.shuffle(first)
    samples = []
    for step, start in enumerate([i % 2 for i in range(WARMUPS)] + first):
        objects = [None, None]
        for i in (start, 1 - start):
            objects[i] = make((base, factory)[i])
        timings = [0, 0]
        observed = [None, None]
        for i in (start, 1 - start):
            run, obj = loops[i], objects[i]
            before = perf_counter_ns()
            result = run(obj, order, replacement)
            timings[i] = perf_counter_ns() - before
            observed[i] = result
        require(observed[0] == observed[1], label)
        require(len(objects[1]) == (0 if op is pop else n), label)
        if op is read and step == 0:
            for key in order:
                require(objects[1][key] == objects[0][key], label)
        if op in (append, write):
            for j, key in enumerate(keys):
                expected = replacement if op is write else values[j]
                require(objects[1][key] == expected, label)
        if step >= WARMUPS:
            samples.append([start, *timings])
        del obj, objects

    builtin = statistics.median(t[1] for t in samples) / n
    native = statistics.median(t[2] for t in samples) / n
    ratios = [t[2] / t[1] for t in samples]
    median = statistics.median(ratios)
    deciles = statistics.quantiles(ratios, n=10, method="inclusive")
    return dict(case=label, builtin_ns=builtin, candidate_ns=native,
                ratio=median, p10=deciles[0], p90=deciles[-1], passed=median < LIMIT,
                samples=samples)


def benchmark(module, n, rounds, seed):
    rng = random.Random(seed)
    report = dict(python=sys.version, platform=platform.platform(), module=module.__name__,
                  size=n, rounds=rounds, seed=seed, warmups=WARMUPS, limit=LIMIT,
                  statistic="median of paired candidate/builtin elapsed time ratios",
                  sample_columns=["candidate_first", "builtin_total_ns", "candidate_total_ns"],
                  types={}, cases=[])
    for base, keys, values, workloads in cases(n, rng):
        factory = getattr(module, base.__name__.title())
        t = type(factory())
        report["types"][base.__name__] = f"{t.__module__}.{t.__qualname__}"
        if t is base:
            raise ValueError(f"{factory} returns a builtin {base.__name__}; "
                             "this benchmark requires a separate implementation")
        for case in workloads:
            report["cases"].append(compare(base, factory, keys, values, case, rounds, rng))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--module", default="cpp")
    parser.add_argument("--size", type=int)
    parser.add_argument("--rounds", type=int)
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--quick", action="store_true", help="32,768 elements, 7 rounds")
    parser.add_argument("--json", type=Path, help="save results and raw paired timings")
    parser.add_argument("--strict", action="store_true", help="exit 1 if any case reaches 1.30x")
    args = parser.parse_args()
    n = args.size if args.size is not None else (32768 if args.quick else 100000)
    rounds = args.rounds if args.rounds is not None else (7 if args.quick else 15)
    if n < 2 or rounds < 3:
        parser.error("need --size >= 2 and --rounds >= 3")
    module = importlib.import_module(args.module)
    enabled = gc.isenabled()
    gc.disable()
    try:
        result = benchmark(module, n, rounds, args.seed)
    finally:
        if enabled:
            gc.enable()
    print(f"{n:,} operations per sample, {rounds} pairs, limit {LIMIT:.2f}x")
    print(f"{'case':<25}{'builtin ns':>11}{'native ns':>11}{'ratio':>9}  p10 .. p90")
    for r in result["cases"]:
        print(f"{r['case']:<25}{r['builtin_ns']:11.2f}{r['candidate_ns']:11.2f}"
              f"{r['ratio']:8.3f}x  {r['p10']:.2f} .. {r['p90']:.2f}  "
              f"{'PASS' if r['passed'] else 'MISS'}")
    if args.json:
        args.json.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return int(args.strict and any(not r["passed"] for r in result["cases"]))


if __name__ == "__main__":
    sys.exit(main())
