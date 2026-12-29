# PyCpp

Write ordinary C++ functions and classes in a Python project. Import them from Python and get completions in PyCharm. The Homebrew package targets Apple Silicon Macs.

## Start

```sh
brew install opus-arc/tap/pycpp
cd /path/to/your/python-project
pycpp init example
```

Use a trusted project with your usual Python environment active. PyCpp uses a private Homebrew environment for generation. It does not install Python dependencies into your project. The first init installs the PyCharm integration for your account. Restart PyCharm once if it is already running. If you use a custom location, set `PYCPP_PYCHARM` to the path of PyCharm.app and optionally `PYCPP_PLUGINS` to the IDE plugins directory. Use `pycpp init --no-ide` for terminal-only development.

For [large inputs and results](NATIVE.md#large-inputs-and-results), borrow
contiguous Python storage with `std::span<const T>`, write into it with
`std::span<T>`, or return a `std::vector<T>` as a typed memoryview. Your
C++ code defines the data layout and operations. See [numeric tables and
buffers](NATIVE.md#numeric-tables-and-buffers) for nested maps, fixed-width
rows and complex arrays. Existing projects can refresh generated files with
`pycpp init example` or `pycpp init` for the classic layout.

## Named packages

Run `pycpp init example` to create the Python package `example`. Edit the
generated `example/pycpp-bridge.hpp` and create your own headers beside it
or in subfolders. No binding declarations or file list in CMake are needed.

```cpp
// example/pycpp-bridge.hpp
#pragma once
#include "src/node.hpp"
#include "math.hpp"
```

```cpp
// example/src/node.hpp
#pragma once
class Node {
    int value_ = 0;
public:
    int add(int n) { return value_ += n; }
};
```

```cpp
// example/math.hpp
#pragma once
inline double lerp(double a, double b, double t = 0.5) {
    return a + (b - a) * t;
}
```

```python
import example

node = example.Node()
assert node.add(3) == 3
assert example.lerp(2, 6) == 4.0
```

- The bridge itself and the package headers it directly includes form the Python interface. Include each public header explicitly. Indirect includes stay private. Use normal C++ include guards or `#pragma once`.
- Organize implementation files anywhere inside the package. CMake picks up every `.cpp`, `.cc` and `.cxx` at the next import, even for private code. Include headers only. Keep unrelated targets and standalone tests outside the package.
- Deleting the bridge gives an empty API and detaches implementation files from the build. Recreate it to resume. In contrast, a missing included header or a syntax error keeps the last good signatures and blocks a stale import. Fix the reported line and use a fresh process.
- The project view groups generated files under `_pycpp/`. A few small files remain on disk at package level. Python uses `__init__.py` to re-export the API, clangd finds the compilation database through `.clangd`, and Git uses `.gitignore` for sharing. The plugin filters generated entries in the PyCharm project tree. Stubs stay indexed.
- Run `pycpp init example` again to refresh an existing package. A source directory with its own bridge can be adopted directly. For an existing C++ directory without a bridge, use `pycpp init example --adopt` and fill in the new bridge. Existing Python entry points and unknown tool directories are protected.

## Classic packages

Use `pycpp init` with no arguments for the original `cpp/api.hpp` starter.
Old projects keep their existing layout. For a **new** `folder/cpp` in the
classic layout use `pycpp init folder --package cpp` or `pycpp init folder/cpp`.
A single new name such as `pycpp init example` now creates `example/` directly.



```cpp
// cpp/api.hpp
#pragma once
double lerp(double a, double b, double t = 0.5);
```

```cpp
// cpp/api.cpp
#include "api.hpp"

double lerp(double a, double b, double t) {
    return a + (b - a) * t;
}
```

```python
import cpp

assert cpp.lerp(2, 6) == 4.0
assert cpp.lerp(2, 6, 0.25) == 3.0
```

## Native functions and inline definitions in 1.3.1

After upgrading, refresh each managed package with its original init command.
Use the same path you used to create each package. Existing .cpp implementations
keep working. You can also add this directly to `cpp/api.hpp`.

```cpp
inline double gain(double x, double scale = 0.5) noexcept {
    return x * scale;
}
```

```python
import cpp

assert cpp.gain(8) == 4
assert cpp.gain(scale=0.25, x=8) == 2
```

Choose a single definition for each function. When moving a definition into a
public header, remove its old declaration and .cpp body. A package with only
`api.hpp` also works via `pycpp init --adopt`. A changed inline body triggers a
rebuild on the next import in a fresh process. A stable interface keeps its
stub unchanged. Clang decides which calls to inline inside the compiled module.
For audio blocks or large loops, put the loop in C++ to reduce calls from Python.

Measure calls with `python benchmarks/functions.py`. Add
`--baseline /path/to/previous/pycpp` to compare against an older launcher
and `--json results.json` to save all 31 timed rounds.

## Native classes in 1.3

A top-level class in `cpp/api.hpp` or `cpp/api_*.hpp` gets a CPython type and a matching
`__init__.pyi` automatically. Put hot, short methods in the header for inlining.
Large methods can stay in `api.cpp`. No export manifest or manual binding is required.

```cpp
// cpp/api_counter.hpp
#pragma once
#include <cstdint>

class Counter {
    std::int64_t total = 0;
public:
    void reset() { total = 0; }
    std::int64_t value() const { return total; }
    void set_value(std::int64_t value) { total = value; }
};
```

```python
import cpp
counter = cpp.Counter()
counter.set_value(191)
assert counter.value() == 191
```

PyCpp 2.1 supports [synchronous function pointer callbacks](NATIVE.md#synchronous-callbacks),
public nested scoped enums and static methods with a defaulted enum template
parameter. A matching free function or static method from the same extension
can run directly in C++ during a callback.

PyCpp 1.5 supports keyword arguments, overloads, public fields and nested
STL containers in the same binding. See
[bulk conversion](NATIVE.md#measuring-one-bulk-call) for numeric inputs and
[borrowed objects](NATIVE.md#borrowed-objects) for nodes that can be deleted.

See [fields and value types](NATIVE.md#fields-and-value-types) for public data,
static methods and scoped enums. For pair, tuple and array keys, use
[unordered maps and sets](NATIVE.md#unordered-maps-and-sets).

PyCpp 1.4.8 supports [direct member pointers](NATIVE.md#direct-member-pointers)
without annotations. If an exported class owns a `Counter counter` member,
an ordinary `Counter* first() { return &counter; }` method returns a live
Python view that keeps its owner alive. [Nested values](NATIVE.md#nested-values)
work in both directions. For example, `std::map<std::pair<int, int>, std::vector<int>>`
corresponds to `dict[tuple[int, int], list[int]]`.

PyCpp 1.4.6 supports [constructor overloads and map results](NATIVE.md#constructor-overloads-and-map-results).
For example, a class can support both `Samples()` and `Samples([1, 2, 3])`.
Nested `std::pair` values become nested tuples. Returning a `std::map` creates
a Python dictionary.

Since 1.4.5, a class can expose [borrowed objects](NATIVE.md#borrowed-objects)
through a stable integer key. For example, `mixer.set_gain(track, 0.5)` accepts a
track reference returned by that mixer. PyCpp checks the type, the owner and
whether the track still exists before passing a C++ pointer.
Since 1.4.7, an accessor such as `playlist.at(i)` can return the same kind of
reference. The child supplies a stable `int key` so the reference follows the
original item when its position changes.

See [class mappings and constraints](NATIVE.md), the [stable-ID chain](examples/chain/cpp/api.hpp)
and [two integer containers](examples/containers/cpp/api.hpp). To build disposable copies and run
the correctness checks and per-operation latency target, use the project Python from this checkout.

```sh
python benchmarks/verify.py --strict --json /tmp/pycpp-results.json
```

## Several packages in one project

From the project root, give the package name first and an optional parent
directory second. Both packages below are independent.

```sh
pycpp init example
pycpp init mix audio
pycpp ls
```

```python
import example
from audio import mix
```

Use `pycpp init example "./audio"` to put a new package directly at
`audio/example`. Choose parent names that are valid Python identifiers for
imports from the project root. For a script beside that package, use
`import example`. PyCpp makes no global changes to Python's search path.

```sh
pycpp move example effects --dry-run
pycpp move example effects
pycpp ls
pycpp pack effects/example
pycpp clear audio/mix --dry-run
```

The package name stays `example`. Its path changes to `effects/example` and
a script at the root now uses `from effects import example`. Update imports
yourself and start a new Python process. A path from `ls` selects a specific
package for move, pack, sync, disable or clear. A unique short name also
works. The one-argument move selects the sole package.

An existing destination, another project boundary, a symlink in the path
or a busy build stops the move. Renames stay on one filesystem. The command
refreshes the compilation database using the previous interpreter. Supply
`--python` to select another one. Use a dot for the project root.


You can also enter a subdirectory and run init there. The nearest PyCharm project or Git working tree defines the boundary, with pyproject.toml and the current directory as fallbacks. Nested locations are remembered under ~/Library/Application Support/PyCpp/projects on this Mac. The list reads these records and top-level packages without a recursive project scan. After a manual directory rename or a project transfer, run init at the new location to register the development files again. A binary-only checkout needs no init.

## C++ editing

Double-click a word in a comment or an identifier in a managed C++ file
to select it, even when clangd offers a larger expression or declaration.
Use **Extend Selection** to grow the selection. Triple-click still selects
the line with PyCharm's default settings.

Paste a block at the desired indentation or on an empty line inside a
function. PyCpp shifts the block together, preserving relative indentation,
aligned arguments, blank lines and multiline string contents. You can start
the selection at the first token or include the leading spaces. For external
text, include the first line's indentation when copying an incomplete block.
One Undo restores the selection's original text. Multi-caret and column
pastes retain PyCharm's standard behavior.

PyCharm's **Reformat Code** action and clangd use four spaces per indent
level by default. Pressing Enter between paired braces keeps the caret
on the indented line inside the block, including when clangd adds a space
before the opening brace. When a signature or call is split after its opening
parenthesis, Enter after a comma keeps the next argument at the previous
argument's indentation. These defaults apply to managed
C++ files. Python formatting, IDE keymaps and other projects are unchanged.

On an existing blank line, typing the first character applies the surrounding
indent in the same undo step. Clicking or moving the caret leaves the text alone.
Wrapped arguments can line up at any column. Backspace and explicit horizontal
positioning inside indentation let you choose a different column. The local
fallback reads common clang-format settings and treats strings, comments and
preprocessor text conservatively. Use clangd Reformat Code for the full style.

Completion re-ranks clangd's suggestions as you type. Exact names and
nearby scopes take priority. Try `cout`, `vector` and lowercase `null` for
`std::cout`, `std::vector` and `nullptr`. An explicit `std::pmr::` scope,
uppercase `NULL` and matching local names still work. Include the
appropriate C++ headers yourself. The plugin does not add includes.

When neither the package nor its ancestors provide a `.clang-format` or
`_clang-format`, init creates a small `.clang-format` in the package. PyCharm
filters the unmodified default in the project view. Customize that file
on disk or use a more specific style under a source directory. If a parent
later adopts a style, rerun the original init command. Init and move remove
only an unchanged PyCpp fallback when they find an inherited policy.
Custom formatting files survive clear.

After upgrading, rerun init for each existing package to pick up the default.
Restart PyCharm once if the plugin was updated while the IDE was open.

## Daily use

- Edit `pycpp-bridge.hpp` and the headers it includes. Classic packages use `api.hpp` and top-level `api_*.hpp`. Put implementation code in any .cpp, .cc or .cxx under the package. CMake picks up new sources on the next build. The generated directory, dot paths and Python bytecode directories are reserved.
- In a trusted PyCharm project, editing a public header or a tracked local include triggers an 800 ms debounce. The plugin saves just that document, refreshes the stub and generates bindings without compiling. It leaves global save settings and keymaps alone. On a header error it keeps the last usable stub. Look in the IDE status bar and `example/_pycpp/cache/error.txt` (classic `cpp/tools/cache/error.txt`).
- Run, Debug and test as usual. The first import in each Python process checks for changes and builds if needed. An invalid interface or failed build stops the import. Restart long-lived Python consoles or kernels after edits. Debugging covers Python.
- In classic mode, keep `api.hpp` even when it contains zero declarations. Global functions, distinguishable overloads and named arguments are supported. Use scalar types, std::string and common std::vector types with simple literal defaults. For classes see [native bindings](NATIVE.md). Keep implementation templates, namespaces, unregistered pointers and conditional APIs private. The header validator uses the package directory, selected C++ standard and Apple SDK. Extra CMake options for the implementation can go in `example/_pycpp/options.cmake` (classic `cpp/tools/options.cmake`) on target `_native`.
- Use `pycpp init --package native_cpp` for a name collision. Select that package later by its full path or the same `--package` option. Use `--std 17` to select C++17 instead of C++20, or `--python /path/to/python` to set the initial compilation database. Runtime builds use the importing interpreter.

## Share sources and prebuilt packages

New packages share editable files by default, including implementation files,
custom formatting and build options. Local tools, caches, generated clangd
settings and machine paths stay private. Run `pycpp init example` (classic
`pycpp init`) to refresh a package or resume development in a trusted source
checkout. Existing 1.4.8 binary-only packages keep their Git rules on refresh.

- Use `pycpp init example --binary-only` to keep editable files local. Back up
  ignored sources separately. Binary-only checkouts are importable, and require
  the original headers and implementation to resume development.
- Use `pycpp init example --share-sources` to include editable files in Git.
  Check newly visible files before staging them.
- Both flags apply to classic packages as well. PyCpp leaves custom ignore rules
  untouched. Switching modes never changes the Git index.

A successful local import publishes a native extension in the package. Before a commit, run your program or use the optional preflight.

```sh
pycpp pack example
git status --short --untracked-files=all -- example/
```

A typical Python 3.11 source checkout includes these files.

```text
example/
├── .gitignore
├── .clang-format
├── pycpp-bridge.hpp
├── src/
├── __init__.py
└── _pycpp/
    ├── __init__.py
    ├── __init__.pyi
    └── _native.cpython-311-darwin.so
```

The Python entry point loads a matching native library directly in a clean checkout. Recipients need a compatible Python, OS, CPU and any external libraries you linked. They do not need Homebrew, a compiler, PyCharm or PyCpp for the standard example. Only import trusted binaries. See the [CPython extension documentation](https://docs.python.org/3/c-api/extension-modules.html) and [ABI compatibility](https://docs.python.org/3/c-api/stable.html).

For multiple CPython minor versions on Apple Silicon, run a single command with the installed interpreters. Repeat this after changes to shared C++ code. Updates retire stale managed builds for other versions. Review additions and deletions together.

```sh
pycpp pack example --python /path/to/python3.11 --python /path/to/python3.14
```

A source edit alone does not rebuild binaries. Do not commit after failed builds or before the new code runs. The tool never stages files, rewrites the Git index, commits or pushes. [Git ignore rules](https://git-scm.com/docs/gitignore) do not hide already tracked files. Init warns and pack reports a failure if private paths remain visible. Inspect a hidden file with `git check-ignore -v --no-index path`. Review reported parent or global rules and remove tracked local files from the index after checking them. On a restored checkout, pack every committed ABI to verify it against your sources. A modified or uncommitted extension must be moved aside before restoration.

## Undo a mistaken init

From the directory in which you ran init, preview the paths or clear immediately.

```sh
pycpp clear example --dry-run
pycpp clear example
```

Clear removes recognized bridge files, compiled output and generated caches. It retains adopted or edited bridge headers. It removes an untouched starter bridge only when the original identity and content match. In classic mode it deletes the untouched starter pair only when it can identify both original files. Edit either file to keep the pair or use `pycpp clear --keep-sources`. Added sources, custom options, unrecognized files and edited scaffolding are retained. The command leaves global tools, IDE plugins and other projects alone. It removes the package ignore rules it owns, so check Git status afterward.

Use `pycpp disable example` to pause and `pycpp init example` to resume. For a classic package after clearing, use `pycpp init --adopt` on an existing source directory containing api.hpp and no conflicting tools or Python entry points.

## Requirements and development

- Apple Silicon macOS with Homebrew, native CPython with development headers and recent Apple Command Line Tools or Xcode including libclang, clangd and the macOS SDK. The extension targets macOS 13 by default. Newer system APIs can require a newer target.
- PyCharm 2025.2 or later with a bundled JBR compiler. The plugin builds locally against your installed IDE. Compatibility has been tested on PyCharm 2025.2.4 with Apple Clang 21, Python 3.11 and 3.14. Other IDE builds can require changes. Rerun init after an IDE or toolchain upgrade.
- Homebrew supplies CMake, Ninja, a private Python 3.14 tool environment and [LSP4IJ](https://github.com/redhat-developer/lsp4ij) 0.30.2. Apple libclang provides the declarations for both Python stubs and CPython bindings. The [pybind11](https://github.com/pybind/pybind11) headers remain available for existing builds. Generated bindings use the Python C API directly. Each dependency has its own license.
- With PyCpp installed, run `python -m unittest discover -s tests -v` for temporary-project tests. Set `PYCPP_BIN` to test another installed launcher.
- To uninstall, clear any development projects you want to dismantle, run `brew uninstall pycpp`, and remove PyCpp for PyCharm in the IDE Plugins page. Keep LSP4IJ if you use it elsewhere.


## Producing the macOS release

The Homebrew formula installs the signed arm64 CLI bundle and a private Python
environment. The bundle contains the launcher, generator, C++ support headers
and IDE sources. Locally generated project extensions belong to each project.
They are outside the release signature.

On a release Mac, install `cpp-amalgamate`, `cppobf`, Xcode and Python 3.11+
and make a Developer ID Application identity available in Keychain. Select
**PyCpp: Produce** in Zed or run the same task from the repository root.

```sh
./.zed/scripts/produce.sh
```

Set `PYCPP_SIGN_IDENTITY` if several identities are present. Use
`PYCPP_TEAM_ID` to require a specific team and `PYCPP_NOTARY_PROFILE` to
submit the exact ZIP with a stored notarytool profile. Produce verifies
the signed bundle again after extraction and writes the archive and SHA-256
under `build/`. Only tracked package files are included. Sign and verify
before publishing a new archive and updating the tap.
