"""Differential and lifetime checks for the integer List/Dict example.

Run in a fresh process, e.g. python -X dev -m benchmarks.stability --module cpp.
"""
import argparse
import gc
import importlib
import operator
import random
import sys

MIN, MAX = -(1 << 63), (1 << 63) - 1
HUGE = 1 << 65536


class SubInt(int):
    pass


def check(condition, message):
    if not condition:
        raise AssertionError(message)


def expect(error, fn, *args, **kwargs):
    try:
        fn(*args, **kwargs)
    except error as exc:
        if error is KeyError:
            check(exc.args == (args[-1],), "missing key not preserved")
        return
    raise AssertionError(f"{fn.__name__} did not raise {error}")


def boundaries(cpp):
    seq, table = cpp.List(), cpp.Dict()
    expect(IndexError, seq.pop)
    expect(KeyError, operator.getitem, table, MIN)
    seq.append(HUGE)
    table[0] = HUGE
    for cls, obj in ((cpp.List, seq), (cpp.Dict, table)):
        expect(TypeError, cls, 1)
        expect(TypeError, cls, key=1)
        expect(TypeError, obj.size, 1)
        for args in ((), (0,), (0, 1, 2)):
            expect(TypeError, obj.set, *args)
        for bad in (True, SubInt(1), None, "1", 1.5, obj):
            expect(TypeError, operator.setitem, obj, 0, bad)
            expect(TypeError, obj.set, 0, bad)
            if obj is seq:
                expect(TypeError, seq.append, bad)
        for key in (None, "1", 0.5):
            expect(TypeError, operator.getitem, obj, key)
            expect(TypeError, operator.setitem, obj, key, HUGE)
        check(len(obj) == 1 and obj[0] is HUGE, "invalid call changed contents")
    expect(TypeError, seq.append)
    expect(TypeError, seq.append, 1, 2)
    expect(TypeError, seq.pop, 0)
    for key in (MIN, -2, 1, MAX):
        expect(IndexError, operator.getitem, seq, key)
        expect(IndexError, operator.setitem, seq, key, 0)
    for key in (MIN - 1, MAX + 1, HUGE, -HUGE):
        expect(OverflowError, operator.getitem, table, key)
        expect(OverflowError, operator.setitem, table, key, 0)
        expect((OverflowError, IndexError), operator.getitem, seq, key)
        expect((OverflowError, IndexError), operator.setitem, seq, key, 0)
    check(seq[-1] is HUGE and seq.pop() is HUGE and len(seq) == 0, "edge pop")
    check(len(table) == 1 and table[0] is HUGE, "overflow changed dictionary")
    for k in (MIN, MAX, -1, 0, 1):
        table[k] = -HUGE
        check(table[k] == -HUGE, "signed 64-bit boundary")
    check(len(table) == 5, "boundary keys collided")


def cluster(cpp):
    # Invert the sample's Fibonacci hash to force wraparound in the final
    # bucket at every resize. This stays a valid functional test for other hashes.
    modulus = 1 << 64
    inverse = pow(0x9E3779B97F4A7C15, -1, modulus)
    keys = []
    for i in range(514):
        x = (-1 - i) * inverse % modulus
        key = x ^ (x >> 33)
        keys.append(key if key <= MAX else key - modulus)
    missing = keys.pop()
    table = cpp.Dict()
    for i, key in enumerate(keys):
        table[key] = i
    expect(KeyError, operator.getitem, table, missing)
    for i in reversed(range(len(keys))):
        check(table[keys[i]] == i, "collision lost a key")
        table.set(keys[i], -i)
    check(len(table) == len(keys), "collision overwrite inserted duplicate")
    check(all(table[k] == -i for i, k in enumerate(keys)), "collision update failed")


def randomized(cpp, seed, steps):
    rng = random.Random(seed)
    seq, table = cpp.List(), cpp.Dict()
    items, mapping, keys = [], {}, []
    for step in range(steps):
        value = rng.choice((rng.getrandbits(100), -rng.getrandbits(100), HUGE, 0, -1))
        action = rng.randrange(6)
        if not items or action < 2:
            seq.append(value)
            items.append(value)
        elif action == 2:
            check(seq.pop() is items.pop(), f"pop at {step}")
        else:
            pos = rng.randrange(-len(items), len(items))
            if action == 3:
                seq[pos] = items[pos] = value
            elif action == 4:
                seq.set(pos, value)
                items[pos] = value
            check(seq[pos] is items[pos], f"list at {step}")

        key = rng.choice(keys) if keys and rng.randrange(2) else rng.randint(MIN, MAX)
        if key in mapping:
            check(table[key] is mapping[key], f"dict at {step}")
        else:
            if step % 13 == 0:
                expect(KeyError, operator.getitem, table, key)
            keys.append(key)
        if rng.randrange(2):
            table.set(key, value)
        else:
            table[key] = value
        mapping[key] = value
        check(len(table) == len(mapping) and len(seq) == len(items), f"length at {step}")
        if step % 2048 == 0:
            gc.collect()
    check(seq.size() == len(items) and table.size() == len(mapping), "size mismatch")
    check(all(table[k] is v for k, v in mapping.items()), "dictionary diverged")
    check(set(table) == set(mapping), "key snapshot diverged")
    snap = iter(seq)
    expected = items.copy()
    while items:
        check(seq.pop() is items.pop(), "list diverged")
    expect(IndexError, seq.pop)
    check(list(snap) == expected, "snapshot invalidated")


def lifetimes(cpp):
    # A dynamically allocated integer avoids CPython's small/immortal int cache.
    token = int("31415926535897932384626433832795")
    gc.collect()
    initial = sys.getrefcount(token)
    for _ in range(16):
        seq, table = cpp.List(), cpp.Dict()
        for i in range(1024):
            seq.append(token)
            table[i] = token
        gc.collect()
        for i in range(512):
            seq[i] = table[i] = i
            check(seq.pop() is token and table[i + 512] is token, "identity lost")
            table[i + 512] = table[i + 512]
        expect(IndexError, seq.set, 1024, token)
        expect(OverflowError, table.set, HUGE, token)
        seq.append(token)
        del seq, table
    gc.collect()
    check(sys.getrefcount(token) == initial, "unbalanced int references")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--module", default="cpp")
    parser.add_argument("--seed", type=int, default=2026)
    parser.add_argument("--steps", type=int, default=20000)
    args = parser.parse_args()
    if args.steps < 1:
        parser.error("--steps must be positive")
    cpp = importlib.import_module(args.module)
    boundaries(cpp)
    cluster(cpp)
    randomized(cpp, args.seed, args.steps)
    lifetimes(cpp)
    print(f"PASS {args.module}: {args.steps} paired steps (seed {args.seed}), "
          "boundaries, collisions and reference lifetimes")


if __name__ == "__main__":
    main()
