# PyCpp

Write ordinary C++ functions and classes in a Python project. Import them from Python and get completions in PyCharm. The Homebrew package targets Apple Silicon Macs.

## Start

```sh
brew install opus-arc/tap/pycpp
cd /path/to/your/python-project
pycpp init
```

Use a trusted project with your usual Python environment active. PyCpp uses a private Homebrew environment for generation. It does not install Python dependencies into your project. The first init installs the PyCharm integration for your account. Restart PyCharm once if it is already running. If you use a custom location, set `PYCPP_PYCHARM` to the path of PyCharm.app and optionally `PYCPP_PLUGINS` to the IDE plugins directory. Use `pycpp init --no-ide` for terminal-only development.

The starter files are immediately usable.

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

After upgrading, run `pycpp init` in the project once per managed package.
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

See [class mappings and constraints](NATIVE.md), the [stable-ID chain](examples/chain/cpp/api.hpp)
and [two integer containers](examples/containers/cpp/api.hpp). To build disposable copies and run
the correctness checks and per-operation latency target, use the project Python from this checkout.

```sh
python benchmarks/verify.py --strict --json /tmp/pycpp-results.json
```

## Several packages in one project

Use the project root as your working directory. A path names the folder that should contain the package. A final component matching the package name is accepted too. These commands create two independent packages.

```sh
pycpp init piano
pycpp init audio/cpp
pycpp ls
```

Each package has its own public headers, generated types, tools and incremental build. PyCharm shows blue C++ and purple header icons for managed files. For a script at the root, give the two Python packages different local names.

```python
from piano import cpp as pitch
from audio import cpp as mix

print(pitch.lerp(2, 6), mix.lerp(10, 20))
```

When running a script directly beside a cpp folder, use the ordinary local import. When importing from the root, choose parent directory names that are valid Python identifiers and avoid names that shadow installed modules. The CLI makes no global changes to Python's search path. Use a fresh Python process after moving a package.

```sh
pycpp move audio/cpp effects --dry-run
pycpp move audio/cpp effects
pycpp ls
pycpp pack effects/cpp
pycpp clear piano/cpp --dry-run
```

The move places the whole package at `effects/cpp`. Update imports yourself. An existing destination, another project boundary, a symlink in the path or a busy build stops the move. Renames stay on one filesystem. The command refreshes the compilation database using the previous interpreter. Supply `--python` to select another one. Use a dot for the project root. The one-argument move selects the sole package. If several packages exist, use the relative source path from the listing. The same paths work with pack, sync, disable and clear. The package name is preserved.

You can also enter a subdirectory and run init there. The nearest PyCharm project or Git working tree defines the boundary, with pyproject.toml and the current directory as fallbacks. Nested locations are remembered under ~/Library/Application Support/PyCpp/projects on this Mac. The list reads these records and top-level packages without a recursive project scan. After a manual directory rename or a project transfer, run init at the new location to register the development files again. A binary-only checkout needs no init.

## Daily use

- Edit `api.hpp` or additional top-level `api_*.hpp` public headers. Put implementation code in any .cpp, .cc or .cxx under the package. CMake picks up new sources on the next build. The tools directory, dot paths and Python bytecode directories are reserved.
- In a trusted PyCharm project, editing a public header or a tracked local include triggers an 800 ms debounce. The plugin saves just that document, refreshes the stub and generates bindings without compiling. It leaves global save settings and keymaps alone. On a header error it keeps the last usable stub. Look in the IDE status bar and `cpp/tools/cache/error.txt`.
- Run, Debug and test as usual. The first import in each Python process checks for changes and builds if needed. An invalid interface or failed build stops the import. Restart long-lived Python consoles or kernels after edits. Debugging covers Python.
- Keep `api.hpp` even when it contains zero declarations. Global, non-overloaded functions with named arguments are supported. Use scalar types, std::string and common std::vector types with simple literal defaults. For classes see [native bindings](NATIVE.md). Keep implementation templates, namespaces, pointers and conditional APIs private. The header validator uses the package directory, selected C++ standard and Apple SDK. Extra CMake options for the implementation can go in `cpp/tools/options.cmake` on target `_native`.
- Use `pycpp init --package native_cpp` for a name collision. Select that package later by its full path or the same `--package` option. Use `--std 17` to select C++17 instead of C++20, or `--python /path/to/python` to set the initial compilation database. Runtime builds use the importing interpreter.

## Share with Python-only collaborators

**Back up your C++ sources separately.** The default Git view deliberately excludes the editable project. A fresh clone will only contain the importable package. A cleanup such as `git clean -fdx` can delete ignored sources.

A successful local import publishes a native extension in the package. Before a commit, run your program or use the optional preflight.

```sh
pycpp pack
git status --short --untracked-files=all -- cpp/
```

The package-local .gitignore admits only the following files for a typical Python 3.11 project.

```text
cpp/
├── .gitignore
├── __init__.py
├── __init__.pyi
└── _native.cpython-311-darwin.so
```

The Python entry point loads a matching native library directly in a clean checkout. Recipients need a compatible Python, OS, CPU and any external libraries you linked. They do not need Homebrew, a compiler, PyCharm or PyCpp for the standard example. Only import trusted binaries. See the [CPython extension documentation](https://docs.python.org/3/c-api/extension-modules.html) and [ABI compatibility](https://docs.python.org/3/c-api/stable.html).

For multiple CPython minor versions on Apple Silicon, run a single command with the installed interpreters. Repeat this after changes to shared C++ code. Updates retire stale managed builds for other versions. Review additions and deletions together.

```sh
pycpp pack --python /path/to/python3.11 --python /path/to/python3.14
```

A source edit alone does not rebuild binaries. Do not commit after failed builds or before the new code runs. The tool never stages files, rewrites the Git index, commits or pushes. [Git ignore rules](https://git-scm.com/docs/gitignore) do not hide already tracked files. Init warns and pack reports a failure if private paths remain visible. Check parent ignore rules if the entire package is hidden.

## Undo a mistaken init

From the directory in which you ran init, preview the paths or clear immediately.

```sh
pycpp clear --dry-run
pycpp clear
```

Clear removes recognized bridge files, compiled output and generated caches. It deletes the untouched starter pair only when it can identify both original files. Edit either file to keep the pair or use `pycpp clear --keep-sources`. Added sources, custom options, unrecognized files and edited scaffolding are retained. The command leaves global tools, IDE plugins and other projects alone. It removes the package ignore rules it owns, so check Git status afterward.

Use `pycpp disable` to pause instead of removing the setup. Run `pycpp init` again to resume. After clearing, use `pycpp init --adopt` on an existing source directory containing api.hpp and no conflicting tools or Python entry points.

## Requirements and development

- Apple Silicon macOS with Homebrew, native CPython with development headers and recent Apple Command Line Tools or Xcode including libclang, clangd and the macOS SDK. The extension targets macOS 13 by default. Newer system APIs can require a newer target.
- PyCharm 2025.2 or later with a bundled JBR compiler. The plugin builds locally against your installed IDE. Compatibility has been tested on PyCharm 2025.2.4 with Apple Clang 21, Python 3.11 and 3.14. Other IDE builds can require changes. Rerun init after an IDE or toolchain upgrade.
- Homebrew supplies CMake, Ninja, a private Python 3.14 tool environment and [LSP4IJ](https://github.com/redhat-developer/lsp4ij) 0.30.2. Apple libclang provides the declarations for both Python stubs and CPython bindings. The [pybind11](https://github.com/pybind/pybind11) headers remain available for existing builds. Generated bindings use the Python C API directly. Each dependency has its own license.
- With PyCpp installed, run `python -m unittest discover -s tests -v` for temporary-project tests. Set `PYCPP_BIN` to test another installed launcher.
- To uninstall, clear any development projects you want to dismantle, run `brew uninstall pycpp`, and remove PyCpp for PyCharm in the IDE Plugins page. Keep LSP4IJ if you use it elsewhere.
