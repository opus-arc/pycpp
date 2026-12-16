import cpp
import random
import sys

def expect(error, callback, *args):
    try:
        callback(*args)
    except error:
        return
    raise AssertionError(f"expected {error}")

assert cpp.blend(2, 6) == 4 and cpp.blend(2, 6, 0.25) == 3
a = cpp.Chain()
left, mid, right = [a.append(x) for x in [191, 342, 567]]
assert a.pop(mid) == 342 and a[right] == 567
assert a.next(left) == right and a.prev(right) == left
assert len(a) == a.size() == 2 and str(a) == 'Chain(size=2)'
assert list(a) == a.values() == [191, 567] and a.get(left) == 191
for fn in [a.get, a.pop, a.next, a.prev]:
    expect(IndexError, fn, mid)
    expect(IndexError, fn, 888)
    expect(OverflowError, fn, -1)
    expect(OverflowError, fn, 2**32)
    expect(OverflowError, fn, 2**130)
    expect(TypeError, fn, 1.0)
expect(IndexError, a.prev, left)
expect(IndexError, a.next, right)
expect(TypeError, cpp.Chain, 1)
expect(OverflowError, a.append, 2**32)
assert a.pop(left) == 191 and a.pop(right) == 567
assert not a and a.values() == []
assert a[a.append(2**32-1)] == 2**32-1
print(a, cpp.Chain.__module__)
rng = random.Random(2026)
a = cpp.Chain()
ref = {}
for _ in range(10000):
    if not ref or rng.random() < 0.51:
        v = rng.randrange(2**32)
        idx = a.append(v)
        assert idx not in ref
        ref[idx] = v
    else:
        idx = rng.choice(list(ref))
        assert a.pop(idx) == ref.pop(idx)
    assert a.values() == list(ref.values()) and len(a) == len(ref)
    if len(ref) >= 2:
        ids = list(ref)
        k = rng.randrange(len(ids)-1)
        assert a.next(ids[k]) == ids[k+1] and a.prev(ids[k+1]) == ids[k]
n = sys.getrefcount(cpp.Chain)
for _ in range(20000):
    cpp.Chain().append(1)
assert sys.getrefcount(cpp.Chain) == n
print("PASS")
