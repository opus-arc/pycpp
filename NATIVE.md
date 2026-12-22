# C++ functions and classes in PyCpp

Use PyCpp 1.3.1 or newer for native free functions. Refresh an existing project with
`pycpp init` once, or use `pycpp init --adopt` for a source-only folder with `cpp/api.hpp`.
Keep a backup of hand-written sources. The package's sharing rules still ignore C++ source files.

## Free functions

In a named 1.4 package, declare global functions and classes directly in
`pycpp-bridge.hpp` or in local headers it includes directly. Classic packages
use `api.hpp` or `api_*.hpp`. Supply a single implementation
in a .cpp file or an inline definition in the public header. Use named parameters
and one public declaration per name. Overloads, templates, variadic functions,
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
there or in any implementation file under the package. Only public methods are exported.
No changes to auto-save, Run, Debug, import syntax, or the package name are needed.
A package can export both classes and functions in a single extension.
The type owns its C++ value in place. There is no Python method forwarding layer.

| C++ declaration | Python protocol |
| --- | --- |
| Implicit constructor or public constructors with distinct argument counts | `C(...)` |
| `size()` returning an integral count | `len(c)` |
| `operator[](key)`, otherwise a non-void `get(key)` | `c[key]` |
| `void set(key, value)` with a getter | `c[key] = value` |
| `void erase(key)` with a getter | `del c[key]` |
| `std::string str()`, `std::string repr()` | `str(c)`, `repr(c)` |
| `C operator+(const C& rhs) const` | `c + other` |
| `bool operator==(const C& rhs) const`, `bool operator<(const C& rhs) const` | equality and ordering between instances of the same class |
| `begin()` and `end()`, otherwise a vector-returning `keys()` or `values()` | `iter(c)` over a snapshot |

Named methods remain callable except for the iterator pair, which only generates
`__iter__`. Empty, one-argument and multi-argument methods use METH_NOARGS, METH_O
and METH_FASTCALL. Class arguments are positional-only. Public parameters need Python-safe
names. Operator operands use the same class by value or const reference. Equality disables
identity hashing. A class that defines only ordering keeps Python identity equality.

### Nested values

In 1.4.8, the following types compose recursively in free functions, methods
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
Nested optionals share the same Python representation for missing values.
Containers hold supported values. Object pointers are handled separately.

### Constructor overloads and map results

In 1.4.6 each public constructor can take a different number of positional
arguments. PyCpp selects the constructor by count before converting the
arguments and emits one `@overload` signature per constructor in the stub.
Constructors with the same argument count still conflict, even when their
types differ. Class parameters cannot have default arguments.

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

Public fields, virtual or static methods, overloaded methods, default arguments on class
methods, inheritance, class templates, user-defined pointer ownership, and over-aligned
objects are outside this subset. Keep helpers private. Use a non-throwing destructor.
For a helper struct with data members or raw pointers, put the struct in a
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
