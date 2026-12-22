# C++ functions and classes in PyCpp

Use PyCpp 1.3.1 or newer for native free functions. Refresh an existing project with
`pycpp init` once, or use `pycpp init --adopt` for a source-only folder with `cpp/api.hpp`.
Package Git rules share editable sources and verified Python builds. Refresh existing projects with `pycpp init` and review newly visible paths before committing. Use `pycpp pack` for each ABI you ship. A trusted source checkout can resume development with the same init command.

## Free functions

In a named 1.4 package, declare global functions and classes directly in
`pycpp-bridge.hpp` or in local headers it includes directly. Classic packages
use `api.hpp` or `api_*.hpp`. Supply a single implementation
in a .cpp file or an inline definition in the public header. Use named parameters
and one declaration per signature. Templates, variadic functions,
consteval functions and non-inline header definitions are outside this interface.

A function with arguments uses CPython METH_FASTCALL with METH_KEYWORDS.
Positional calls read the argument array directly. Keyword calls also match
names and check for missing, duplicate or unexpected arguments. Functions
without arguments use METH_NOARGS. Names and literal defaults appear in both
the .pyi file and inspect.signature. Defaults can be simple decimal numbers,
booleans or ordinary UTF-8 string literals. Put computed defaults behind a
separate function. A boolean parameter now requires a Python bool. Pass str
for std::string. Out-of-range integers raise OverflowError. Native classes and
functions share the same argument conversion and C++ exception handling.

## Classes

Declare a top-level concrete class or struct in an existing public header. Define methods
there or in any implementation file under the package. Only public members are exported.
No changes to auto-save, Run, Debug, import syntax, or the package name are needed.
A package can export both classes and functions in a single extension.
The type owns its C++ value in place. There is no Python method forwarding layer.

| C++ declaration | Python protocol |
| --- | --- |
| Implicit constructor or distinguishable public constructors | `C(...)` |
| `size()` returning an integral count | `len(c)` |
| `operator[](key)`, otherwise a non-void `get(key)` | `c[key]` |
| `void set(key, value)` with a getter | `c[key] = value` |
| `void erase(key)` with a getter | `del c[key]` |
| `std::string str()`, `std::string repr()` | `str(c)`, `repr(c)` |
| Same-type arithmetic operators | `c + other`, `c - other`, `c * other`, `c / other` |
| `bool operator==(const C& rhs) const`, `bool operator<(const C& rhs) const` | equality and ordering between instances of the same class |
| `operator()` | `c(x)` |
| `begin()` and `end()`, otherwise a sequence-returning `keys()` or `values()` | `iter(c)` over a snapshot |

Named methods remain callable except for the iterator pair, which only generates
`__iter__`. Ordinary methods, static methods and constructors accept keyword arguments
and simple literal defaults. The dedicated single-`pycpp::Int` handle path and Python
protocol slots keep positional arguments. Operator operands use the same class by
value or const reference. Equality disables identity hashing.

### Fields and value types

```cpp
#include <vector>
enum class Mode { fast, careful };
struct Point { int x = 0; int y = 0; };
class Stats {
public:
    const int id = 1;
    std::vector<Point> points;
    Mode mode = Mode::fast;
    static constexpr int limit = 64;
    inline static int total = 0;
    static int add(int x, int amount = 1) { return x + amount; }
};
```

```python
s = cpp.Stats()
s.mode = cpp.Mode.careful
p = cpp.Point(x=1, y=2)
rows = s.points
rows.append(p)
s.points = rows
cpp.Stats.set_total(7)
assert cpp.Stats.total == 7 and cpp.Stats.add(x=2) == 3
```

Public instance fields use checked getters and setters. `const` fields are read-only.
A container or value struct is a snapshot. Edit the snapshot and assign it back.
A static data member has a class-level getter. Write mutable static data through
`Class.set_name(value)` so replacing a type attribute cannot silently shadow C++
storage. Define static members in C++ or use `inline static`. Private fields stay hidden.

Simple exported, copyable `struct` values work in arguments, results and nested containers.
A plain aggregate with public fields supports the default and all-field constructors.
Use named parameters for other constructors. Values must be safe to copy. Raw pointers,
reference fields, volatile storage and mutable object keys are excluded. A scoped
`enum class` maps to a Python `Enum` with checked member types. For pointer-based
objects use a direct member view or a stable lookup as described below.

### Nested values

The following types compose recursively in free functions, methods, fields
and constructor arguments. Pass values or const references. The generator
resolves C++ type aliases and emits the complete Python type in the stub.

| C++ type | Python value |
| --- | --- |
| Signed and unsigned integers through `long long`, including `char` | `int` within the C++ range |
| `pycpp::Int` | Exact Python `int` |
| `bool`, `std::string` | `bool`, UTF-8 `str` |
| `float`, `double`, `long double` | `float` at Python double precision |
| `std::complex<T>` with a floating-point component | `complex` |
| `std::vector<T>`, `std::list<T>`, `std::deque<T>` | `list[T]` |
| `std::pair<A,B>`, `std::tuple<Ts...>` | A tuple of the declared length |
| `std::array<T,N>` | A tuple of length N |
| `std::map<K,V>`, `std::unordered_map<K,V>` | `dict[K,V]` |
| `std::set<T>`, `std::unordered_set<T>` | `set[T]` |
| `std::optional<T>` | `T` or `None` |
| `std::queue<T>`, `std::forward_list<T>` | `list[T]` in front-to-back order |
| `std::stack<T>` | `list[T]` with the top at the end |
| `std::priority_queue<T>` | `list[T]` with the highest priority first |
| `std::multiset<T>`, `std::unordered_multiset<T>` | `list[T]` including repetitions |
| `std::multimap<K,V>`, `std::unordered_multimap<K,V>` | `list[tuple[K,V]]` including repeated keys |
| `std::valarray<T>` | `list[T]` of numbers |
| `std::bitset<N>` | Nonnegative Python integer of up to N bits |
| `std::byte` | Python integer in 0–255 |
| `std::variant<Ts...>` | Union of distinguishable Python types |
| `std::monostate` | `None` |

For example, a pair of integers can identify the positions where that pair occurs.

```cpp
#include <map>
#include <utility>
#include <vector>
using Positions = std::map<std::pair<int, int>, std::vector<int>>;
inline Positions echo(const Positions& positions) { return positions; }
```

```python
positions = {(1, 2): [0, 2], (2, 1): [1]}
assert cpp.echo(positions) == positions
```

Use a Python dict for map arguments and a tuple for pair or tuple arguments.
Map keys and set elements must be hashable in Python. The chosen C++ container
must also support the required comparison or hash. Supply a suitable hasher
for unordered containers when the standard library has none for the key type.
Nested `optional<optional<T>>` would lose the distinction between null states and
is rejected. Duplicate keys or set elements after conversion raise an error.

### Numeric tables and buffers

Use `std::map` for sorted iteration and `std::unordered_map` for hashed keys.
For tuple, pair and array keys, `pycpp::unordered_map` supplies a recursive
hasher. All three map to Python `dict`. You can use `using std::map;` or a
concrete instantiation of a template alias in a public header.
Include the generated support header for the `pycpp::` aliases.
In classic packages its path is `tools/pycpp.hpp`.

```cpp
#include "_pycpp/pycpp.hpp"
#include <map>
#include <numeric>
#include <span>

using std::map;
using std::tuple;
using std::vector;
using Positions = pycpp::unordered_map<tuple<int, int>, vector<int>>;

inline map<int, int> counts(map<int, int> data) { return data; }
inline Positions index_pairs(Positions data) { return data; }
inline vector<map<int, vector<double>>> weights(vector<map<int, vector<double>>> data) {
    return data;
}
inline pycpp::Matrix<float, 3> points(pycpp::Matrix<float, 3> xyz) { return xyz; }
inline double total(std::span<const double> data) {
    return std::accumulate(data.begin(), data.end(), 0.0);
}
```

```python
from array import array
import example

assert example.counts({4: 3}) == {4: 3}
assert example.index_pairs({(2, 4): [0, 3]}) == {(2, 4): [0, 3]}
assert example.weights([{5: [0.125]}]) == [{5: [0.125]}]
assert example.points([[1, 2, 3]]) == [(1.0, 2.0, 3.0)]
assert example.total(array('d', [1.25, 2.5])) == 3.75
```

- `float` uses single precision in C++. `double` retains Python float precision.
  Both convert back to Python `float`. A fixed row has a checked width. Each row
  of a returned matrix is a tuple. Use `vector<vector<T>>` for ragged rows.
- A matching C-contiguous, native-endian two-dimensional buffer can populate
  `vector<array<T, N>>` in one copy and `vector<vector<T>>` in row copies.
  Matching complex64 and complex128 NumPy buffers work for float and double
  complex vectors. NumPy stays optional.
- C++20 `std::span<const T>` and `std::span<const T, N>` take numeric inputs.
  A matching, aligned, contiguous one-dimensional buffer is borrowed for the
  call. Other inputs, including ordinary lists, use checked vector conversion.
  Never retain the span or its pointers. Keep the backing storage unchanged
  during the call. Use owned vectors for fields, constructor arguments and results.
  C++17 supports the owning forms.
- `std::chrono::duration<Rep, Period>` maps to an integer or float count in
  its declared unit. A `time_point` uses the duration count relative to its
  clock's epoch. Integer nanoseconds stay exact. No clock conversion occurs.
- `std::wstring`, `std::u16string`, `std::u32string` and C++20 `std::u8string`
  map to `str` using strict Unicode conversion. `std::filesystem::path` accepts
  Python filesystem paths, including `pathlib.Path`, and returns `str`.

### Training tensors

Choose the ownership rule in the C++ signature. Existing vector and map
bindings still produce Python lists and dictionaries. The tensor interfaces
work with C++17 and C++20. They require the generated support header.

| C++ declaration | Python boundary | Typical use |
|---|---|---|
| `pycpp::TensorView<const int64_t, 2>` | Borrow a typed buffer for one call | Token IDs, batch × time |
| `pycpp::TensorView<const float, 4>` | Borrow strided data, including transposes | Attention, batch × heads × time × width |
| `pycpp::TensorView<float, 2>` | Borrow writable, non-overlapping elements | Parameters and AdamW moments |
| `pycpp::Tensor<float, 3>` argument | Copy into owned C-order storage | Input retained by a C++ model |
| `pycpp::Tensor<float, 3>` result | Move the allocation into a Python memoryview | Activations, predictions or gradients |

```cpp
// Named package. For the classic layout include "tools/pycpp.hpp".
#include "_pycpp/pycpp.hpp"

inline void scale(pycpp::TensorView<float, 2> x, float gain) {
    pycpp::gil_scoped_release release;
    for (size_t i = 0; i < x.shape()[0]; ++i)
        for (size_t j = 0; j < x.shape()[1]; ++j)
            x(i,j) *= gain;
}

inline pycpp::Tensor<float, 2> transpose(pycpp::TensorView<const float, 2> x) {
    pycpp::Tensor<float, 2> y({x.shape()[1], x.shape()[0]});
    for (size_t i = 0; i < x.shape()[0]; ++i)
        for (size_t j = 0; j < x.shape()[1]; ++j)
            y(j,i) = x(i,j);
    return y;
}
```

```python
import example
import numpy as np

x = np.arange(12, dtype=np.float32).reshape(3, 4)
example.scale(x[:, ::2], 0.5)      # Updates x in place.
view = example.transpose(x[::-1])
y = np.asarray(view)               # Shares the returned C++ allocation.
np.testing.assert_array_equal(y, x[::-1].T)
```

**Inputs.** PyCpp pins a [Python buffer](https://docs.python.org/3/c-api/buffer.html)
until the call finishes. Pass a NumPy array, an array.array, a typed
memoryview or another direct exporter. For a dense CPU PyTorch tensor without
autograd, PyCpp uses [Tensor.numpy()](https://docs.pytorch.org/docs/stable/generated/torch.Tensor.numpy.html)
with its default sharing behavior. This path requires NumPy. No device copy,
implicit detach or dtype cast is performed. Keep using vectors for Python lists.

- Match the rank and native dtype exactly. Supported elements include signed
  and unsigned 8/16/32/64-bit integers, `pycpp::float16_t`, float, double and
  complex float and double. Rank zero represents a scalar.
- Use `TensorView<const bool, N>` for boolean masks and uint8_t for owned
  masks. Boolean view indexing treats every nonzero byte as true. Its
  `data()` exposes the underlying unsigned bytes.
  On Apple Silicon, `TensorView<const pycpp::bfloat16_t, N>` and its
  writable form accept CPU PyTorch BF16 tensors. Convert BF16 results to
  float in C++ when returning owned storage.
- Strides are in elements. Read-only inputs can use negative or zero strides.
  Writable views require a layout PyCpp can prove has no internal overlap.
  Separate mutable arguments must have disjoint storage unless the kernel
  explicitly handles aliasing. Misaligned storage and fractional element
  strides are rejected.
- Check `is_contiguous()` before indexing `data()` as a flat array. For a
  transpose or slice use `x(i,j)` or `x.strides()`. Use `x.at(i,j)` when
  indices need bounds checks. Validate shape relationships between inputs
  before starting a kernel.

**Lifetime.** Never save a borrowed view or pointer after the call. PyCpp
rejects views as exported results, fields, constructor arguments or nested
values. For long-lived training state, accept an owning tensor once and move
it into a C++ class. A returned tensor reference or field is a snapshot.
An owned tensor can also adopt an existing vector with
`pycpp::Tensor<float, 2>({rows, cols}, std::move(values))`. A shape mismatch
raises ValueError. Returning tensors by value in a pair, tuple, vector or
map also transfers their storage. Slices keep the exporter alive.
Use `torch.from_numpy(np.asarray(view))` to share a compatible result with
CPU PyTorch. These calls do not build a PyTorch autograd graph.

**Long calls.** Create `pycpp::gil_scoped_release` once inside a pure C++
region entered with the GIL held. Its destructor restores the thread state
on return or exception. Keep Python API calls and Python-backed handles like
`pycpp::Int` outside this region. Prevent concurrent writes, resizing and
reuse of the same mutable model while a kernel runs. The guard lets other
Python threads run and does not parallelize a kernel on its own.

**Verification.** From a disposable copy of [examples/training](examples/training),
run `pycpp init --adopt --no-ide` with NumPy and PyTorch in the active
environment, then `python check.py`. The fixture freezes embeddings, applies
layer normalization, trains one linear projection for three steps and checks
the loss, gradients, parameters and both moments. A separate test uses
interleaved Q/K/V views. These small reference loops test data exchange.

For single-call measurements run `python benchmarks/tensors.py` in the
repository. Add `--baseline /absolute/path/to/previous/pycpp` to rebuild the
original vector signatures with another version. The first three rows use
the same signatures on each side. The final two switch from list results
to a memoryview or in-place updates. Timings exclude compilation, imports,
input preparation and validation.

### Queues and repeated keys

```cpp
#include <queue>
#include <utility>
using Row = std::pair<int, std::pair<int, int>>;
using Heap = std::priority_queue<Row>;
inline Heap priorities(Heap rows) { return rows; }
```

```python
rows = [(3, (1, 4)), (7, (0, 2)), (3, (1, 4))]
assert cpp.priorities(rows) == [(7, (0, 2)), (3, (1, 4)), (3, (1, 4))]
```

Input builds a queue by pushing each item in order. Output uses repeated
`top()` and `pop()` on a snapshot. A default heap puts the largest pair first,
breaking ties by the second element in descending order. A `std::greater<Row>`
heap puts the smallest first. Equivalent priorities have no stability guarantee.
If frequency ties must select the smallest pair, use a comparator for that rule.
Converting the whole heap costs O(n log n). Keep the heap in C++ and return
one item at a time when only the top is needed.

Unordered multi-containers preserve multiplicity with unspecified iteration order.
For compound keys, the optional helper header also offers
`pycpp::unordered_multimap<K,V>` and `pycpp::unordered_multiset<T>`.
Variant conversion distinguishes Python types before conversion. For example,
`std::variant<int, std::string, std::monostate>` accepts an integer, string or None.
Use distinct shapes or an explicit tag for alternatives such as int and long
or two vector types that would be indistinguishable in Python.

### Unordered maps and sets

`std::unordered_map<int, int>` and maps with string keys or a custom hasher work
unchanged. `std::unordered_map<std::pair<int, int>, int> table;` fails with Apple's
C++17 and C++20 standard library because the default pair hash is unavailable.
Use the optional aliases for composite keys. The named package header is shown
below. For classic packages include `"tools/pycpp.hpp"`.

```cpp
#include "_pycpp/pycpp.hpp"
#include <set>
using Pair = std::pair<int, int>;
using Positions = pycpp::unordered_map<Pair, std::set<int>>;
using Seen = pycpp::unordered_set<Pair>;
inline Positions echo(const Positions& x) { return x; }
```

```python
assert cpp.echo({(1, 2): {0, 3}}) == {(1, 2): {0, 3}}
```

These aliases reuse the standard hash for each supported key and combine hashes
of pair, tuple and array elements recursively. They leave `std` untouched. A fresh
source checkout obtains the support header when you run `pycpp init`.

### Constructor overloads and map results

Overloads on constructors, free functions and ordinary methods are selected by
argument names, arity and unambiguous Python types before converting inputs.
The generated stub lists every overload. `inspect.signature` exposes one signature
for non-overloaded callables. A Python integer cannot distinguish `int` from `long`
in an otherwise identical call. Such calls raise `TypeError`. Use distinct names
for that case. Iterators are never consumed to guess which overload to use.

A method or free function returning a `std::map` by value or const reference
produces a new Python dictionary in C++ iteration order. Mutating the dict
or its nested lists leaves the original C++ values unchanged.

```cpp
#include <map>
#include <utility>
#include <vector>

class Samples {
    std::map<std::pair<int, int>, int> counts;
public:
    Samples() = default;
    explicit Samples(const std::vector<int>& data) {
        for (std::size_t i = 1; i < data.size(); ++i)
            ++counts[{data[i - 1], data[i]}];
    }
    const std::map<std::pair<int, int>, int>& frequencies() const {
        return counts;
    }
};
```

```python
assert cpp.Samples().frequencies() == {}
s = cpp.Samples([1, 2, 1, 2])
assert s.frequencies() == {(1, 2): 2, (2, 1): 1}
```

### Conversion and lifetime

Use values or const references. Input temporaries live for the call. Do not retain
references to those temporaries. Strings use UTF-8. Vector conversions copy, as does
iteration, which takes O(n) time and memory at iterator creation. Iterators must produce
supported scalar values. A snapshot avoids dangling native iterators after mutation.
Use an explicit C++ bulk method for repeated work. A batch of integers can be accepted as
`const std::vector<std::uint32_t>& ids`. Releasing the GIL is outside this interface.

For a batch of exported records, returning `const std::vector<Row>&` gives Python
an independent snapshot. Returning a vector by value lets the binding move its
owned records into Python objects when their C++ move constructors are safe.
Both forms yield an ordinary Python list. A pointer to a removable node needs
a [checked reference](#borrowed-objects) to preserve its identity.

Virtual methods, inheritance, class templates, user-defined pointer ownership and over-aligned
objects are outside this subset. Keep helpers private. Use a non-throwing destructor.
To keep an internal helper struct or raw pointers private, put the struct in a
separate header. Include it from the public class header, and include only
the public class header from `pycpp-bridge.hpp`. The helper remains available
to C++ and its edits are tracked without exposing its fields to Python.

An invalid declaration fails generation with a source location where possible.
C++ constraints that require template instantiation can fail at compile time.
A failed build blocks importing an obsolete binary. Restart persistent consoles after changes.

In a named package use `#include "_pycpp/pycpp.hpp"` for the optional `pycpp::Int`
type. Custom build options belong in `_pycpp/options.cmake`.

## Direct member pointers

Since 1.4.8 an ordinary instance method can return a mutable pointer to a
direct member stored by value. Expose both classes through the bridge. No
annotation, public field, copy constructor or integer key is required.

```cpp
class Counter {
    int count = 0;
public:
    void increment() { ++count; }
    int value() const { return count; }
};
class Board {
    Counter left, right;
public:
    Counter* first() { return &left; }
    Counter* second() { return &right; }
};
```

```python
board = cpp.Board()
counter = board.first()
assert isinstance(counter, cpp.Counter)
counter.increment()
assert board.first().value() == 1 and board.second().value() == 0
del board
assert counter.value() == 1
```

The Python view keeps the parent alive and exposes the member's bound methods.
Several views can share the same native value. Each call may create a new
Python wrapper. A null pointer returns `None`. PyCpp compares non-null pointers
with the declared members of the current owner. An unexpected address raises
`ReferenceError`. Pointer fields, references, allocations, array elements and
container elements do not qualify as direct members. Keep the member alive at
the same address for the owner's lifetime. For removable children use the
stable lookup below. An explicit lookup takes precedence for its child type.

## Borrowed objects

Since 1.4.5, an instance can lend Python a typed reference to a child.
The owner supplies one public lookup per child type. Use a stable C++ `int`
key that stays unique for the entire lifetime of the owner, including after
removal. A moving vector index or a reusable slot number does not qualify.

For example, place the child definition in a helper header and expose only
the owner header through the bridge.

```cpp
// track.hpp
#pragma once
struct Track { int key; double gain; };
```

```cpp
// mixer.hpp
#pragma once
#include "track.hpp"
#include <unordered_map>

class Mixer {
    std::unordered_map<int, Track> tracks{{3, {3, 0.5}}};
public:
    [[clang::annotate("pycpp:lookup")]]
    Track* track(int key) {
        auto it = tracks.find(key);
        return it == tracks.end() ? nullptr : &it->second;
    }
    Track* loudest() {
        Track* best = nullptr;
        for (auto& [key, t] : tracks)
            if (!best || t.gain > best->gain) best = &t;
        return best;
    }
    double gain(const Track* t) const { return t->gain; }
    void set_gain(Track* t, double level) { t->gain = level; }
    void remove(int key) { tracks.erase(key); }
};
```

```python
import cpp
mixer = cpp.Mixer()
track = mixer.track(3)
assert isinstance(track, cpp.MixerTrackRef) and track.key == 3
assert mixer.loudest().key == track.key
mixer.set_gain(track, 0.75)
assert mixer.gain(track) == 0.75
mixer.remove(3)
# mixer.gain(track) now raises ReferenceError.
```

The generated reference keeps the owner alive and exposes a read-only
`key`. It holds no child address. Calling the lookup with a missing key raises
`KeyError`. Passing an integer, `None` or the wrong reference type raises
`TypeError`. A reference from another instance of the same owner class raises
`ValueError`. A key that has disappeared raises `ReferenceError` when used.

Since 1.4.7, other instance methods such as `loudest()` can also return a
borrowed `T*` when the owner declares a lookup for `T` and the child has a
public `int key` field. A positional accessor can use the same mechanism.
PyCpp reads the key from the returned object and verifies that the owner's
lookup returns that exact object. A null or mismatched result raises
`ReferenceError`. The child must be alive and readable until this check
finishes. Only the stable lookup takes the `pycpp:lookup` annotation.
The lookup alone and pointer arguments do not require a key field.

The annotated method must return a mutable class or struct pointer for a
live key and `nullptr` for a missing one. Keep the lookup side-effect free.
PyCpp runs it again for each pointer argument after converting all ordinary
arguments. The owner must keep the resolved objects valid throughout the
native call. Avoid re-entering Python or mutating the storage in ways that
invalidate pointers during that call. Never delete a borrowed object through
a reference or retain its address beyond the call. Reusing a key would let
an old reference select a different object. PyCpp cannot detect such reuse.

Use `T*` or `const T*` for arguments on ordinary instance methods of that
same owner. Constructors, free functions, unregistered pointer results and
ownership transfer are outside this interface. Only the key is visible in Python.
Reuse the reference in a loop to avoid a second lookup and a Python allocation
per call. A method that takes a key directly remains useful when you already
have that key.

## Choose storage for the workload

- [Chain](examples/chain/cpp/api.hpp) uses ordinary uint32_t values. Stable IDs survive deletion.
  A deleted slot is retained and invalidated. Invalid IDs throw std::out_of_range.
- [List and Dict](examples/containers/cpp/api.hpp) use `#include "tools/pycpp.hpp"` for
  `pycpp::Int`. This reference-counted value preserves exact Python integers, even very large ones.
  The default empty state is distinct from Python zero. bool and int subclasses are rejected as values.
  Use ordinary native integers for arithmetic. There is no support for arbitrary Python object cycles.
  Keep all Int operations and destruction under the GIL and inside the owning interpreter.
- For ordinary storage use `std::vector<pycpp::Int>` and move values. The example List uses a
  manually grown array of handles so resizing moves only pointer bits. A handle obtained by
  `release()` owns one reference. Consume it exactly once with `Int::take()`.
  `Int::borrow()` adds a reference to a live handle. Never use a null or expired handle.
  The example retains capacity until destruction and supports negative indices and tail pop.
- The example Dict uses signed 64-bit integer keys, open addressing and linear probing.
  Its iteration follows bucket order. It has no deletion, slicing, insertion-order guarantee
  or protection against intentionally adversarial keys. These examples cover a subset of
  the built-ins for measuring equivalent operations.

Implement bounds and membership checks in C++. std::out_of_range becomes IndexError,
pycpp::KeyError becomes KeyError with the first argument, std::invalid_argument becomes
ValueError and std::overflow_error becomes OverflowError. Other standard exceptions become
RuntimeError except for allocation failures, which become MemoryError.

## Validation

From a checkout, with the updated CLI installed, run the following commands. Set
`PYCPP_BIN` to an absolute launcher path to test an isolated installation.

```sh
python -m unittest discover -s tests -v
python -m unittest discover -s benchmarks -v
python benchmarks/verify.py --strict --json /tmp/pycpp.json
```

The verification runner copies both examples into temporary projects, checks generated
stubs, runs the chain and integer-container tests, and reports the paired median time
ratio for each of 11 operations. It never initializes a package in the checkout.
The default uses 100,000 elements, 3 warm-ups and 15 pairs per operation. Use
`--std 17`, `--seed 2027`, `--size 4096` or `--rounds 31` for additional runs.
Each type receives a separate Python code object for interpreter specialization.
Setup and result verification are outside the timer. Python loops, assignment,
method dispatch and conversions are inside. The JSON includes the raw timings.
The strict test requires every median ratio to be below 1.30. It measures elapsed
time on the host. It does not measure energy or isolate only the cost of the binding.
The ratio depends on the Python version, compiler, input data and implementation.
The built-ins have interpreter specializations unavailable to custom types.

Where the CPython headers expose compact integer macros, generated readers take the
fast path for exact compact ints and fall back to checked conversion otherwise.
On CPython 3.11, zero and single-digit exact integers can be read directly
when the target type covers the digit and its sign. Other values use the Python C API.
Set `target_compile_definitions(_native PRIVATE PYCPP_PORTABLE_LONG=1)` in
`cpp/tools/options.cmake` to test the fallback on the same interpreter.


### Measuring one training call

Use the bulk benchmark to measure a single call per sample. Each build uses
the same C++ definitions. The runner alternates builds in randomized order,
checks every result and records the raw samples. Input creation, compilation,
import, output validation and disposal of Python results are outside the timer.
Input cases include a C++ checksum. The output cases read snapshots from
an existing model. NumPy cases run when NumPy is already available.

```sh
python benchmarks/bulk.py --baseline "$OLD_PYCPP" --cli "$PYCPP_BIN" --json bulk.json
python benchmarks/objects.py --baseline "$OLD_PYCPP" --cli "$PYCPP_BIN" --json objects.json
```

The second benchmark repeats short operations to resolve constructor, member
view and node reference costs. Its timings include the Python loop and the
release of temporary objects. A node reference still resolves the key against
its owner on every use. An owner keeps one extra pointer to its module's type
table. Child addresses are never cached for removable nodes.

On GIL builds, exact numeric lists and tuples can populate a vector directly.
A conversion hook, subclass or unsupported element shape takes the snapshot
path. Compatible 1-D, contiguous, native-format buffers from memoryview,
bytes, bytearray, array.array and NumPy arrays can populate numeric vectors
without creating a Python object for every input element. The vector owns
its storage. No Python buffer is retained after conversion. A returned
`std::vector<int>` still becomes an independent Python list of integers.
