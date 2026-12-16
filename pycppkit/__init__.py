"""Small macOS C++ packages for Python projects."""
import argparse
import hashlib
import json
import keyword
import os
import re
from pathlib import Path
import shutil
import subprocess
import sys

from .project import ENTRY, clear, check_paths, install_files, matches, validate_init
from .runtime import digest, prepare

VERSION = '1.1.0'


def output(*cmd):
    return subprocess.check_output(cmd, text=True).strip()


def tool_prefix():
    # Homebrew can resolve the interpreter symlink into a versioned Cellar.
    prefix = Path(sys.prefix)
    if len(prefix.parents) >= 4 and prefix.parents[2].name == 'Cellar':
        stable = prefix.parents[3]/'opt/pycpp/libexec'
        if stable.exists() and stable.samefile(prefix):
            return stable
    return prefix


def brew_tool(name):
    for prefix in (Path(sys.prefix).parents[0], Path('/opt/homebrew'), Path('/usr/local')):
        binary = prefix/'bin'/name
        if binary.is_file() and os.access(binary, os.X_OK):
            return str(binary)
    return shutil.which(name)


def init(pkg, opts):
    kind = validate_init(pkg, opts.adopt)
    import pybind11
    sdk = output('/usr/bin/xcrun', '--show-sdk-path')
    clang = output('/usr/bin/xcrun', '-f', 'clang++')
    lib = Path(clang).parents[1]/'lib/libclang.dylib'
    config = pkg/'tools/pycpp.json'
    old = json.loads(config.read_text()) if config.exists() else {}
    std = opts.std or old.get('std', '20')
    cmake, ninja = brew_tool('cmake'), brew_tool('ninja')
    if not (cmake and ninja and lib.is_file()):
        raise ValueError('Requires Apple command line tools with libclang, CMake >= 3.24 and Ninja.')
    py = opts.python or shutil.which('python') or shutil.which('python3') or sys.executable
    output(py, '-I', '-c', 'import sys; assert sys.version_info >= (3, 9), "Python 3.9+ required"')
    version = hashlib.sha256(Path(__file__).with_name('generate.py').read_bytes() +
                             (std + clang + sdk + output(clang, '--version')).encode()).hexdigest()
    prefix = tool_prefix()
    bind = Path(pybind11.get_include())
    if bind.is_relative_to(sys.prefix):
        bind = prefix/bind.relative_to(sys.prefix)
    cfg = dict(cmake=cmake, ninja=ninja, tool=str(prefix/'bin/python'), bind=str(bind),
               clang=clang, sdk=sdk, std=std, libclang=str(lib), generator=version,
               resource=output(clang, '-print-resource-dir'))
    if not opts.no_ide:
        from .pycharm import setup
        setup()
    install_files(pkg, kind, cfg)
    subprocess.run([py, '-I', str(pkg/'tools/runtime.py')], check=True)
    print(f'{pkg} ready · C++{std} · import {pkg.name} · {py}')
    check_git(pkg, strict=False)
    print('Back up local C++ sources separately. Run or use pycpp pack before sharing.')


def check_git(pkg, strict):
    if not shutil.which('git'):
        return
    inside = subprocess.run(['git', 'rev-parse', '--is-inside-work-tree'],
                            capture_output=True, text=True)
    if inside.returncode:
        return
    paths = output('git', 'ls-files', '-z', '--cached', '--others', '--exclude-standard',
                   '--', pkg.name + '/').split('\0')
    visible = {p[len(pkg.name)+1:] for p in paths if p}
    public = {'.gitignore', '__init__.py', '__init__.pyi'}
    public.update(p.name for p in pkg.glob('_native.cpython-*-darwin.so')
                  if re.fullmatch(r'_native\.cpython-3\d+t?-darwin\.so', p.name))
    # A prior ABI can have been retired by this build but remain in the index until git add -A.
    visible = {n for n in visible if (pkg/n).exists() or (pkg/n).is_symlink()}
    issues = []
    if visible - public:
        issues.append('private files still tracked or visible to Git: ' + ', '.join(sorted(visible - public)[:8]))
    if public - visible:
        issues.append('files hidden by other Git rules: ' + ', '.join(sorted(public - visible)))
    if issues:
        note = ' / '.join(issues) + '. Review git status before sharing. The index was not changed.'
        if strict:
            raise ValueError(note)
        print('Warning: ' + note, file=sys.stderr)


def pack(pkg, interpreters):
    if not matches(pkg/'__init__.py', ENTRY) or not (pkg/'tools/pycpp.json').is_file():
        raise ValueError('Run pycpp init in your source checkout first.')
    for py in interpreters or [shutil.which('python') or shutil.which('python3') or sys.executable]:
        subprocess.run([py, '-I', '-c',
                        'import os,sys,importlib; sys.path.insert(0,os.getcwd()); '
                        'importlib.import_module(sys.argv[1])', pkg.name], check=True)
    check_git(pkg, strict=True)
    files = json.loads((pkg/'tools/cache/exports.json').read_text())['files']
    for module in pkg.glob('_native.cpython-*-darwin.so'):
        if module.is_symlink() or not module.is_file() or files.get(module.name) != digest(module):
            raise ValueError(f'Unverified extension {module}. Move it aside before sharing.')
    for name, sha in sorted(files.items()):
        if not re.fullmatch(r'_native\.cpython-3\d+t?-darwin\.so', name) or digest(pkg/name) != sha:
            raise ValueError('Exported builds changed or missing. Rebuild all required interpreters.')
        print(f'{pkg.name}/{name}  sha256={sha}')


def main():
    cli = argparse.ArgumentParser(description='Use C++ from Python in the current project.')
    cli.add_argument('--version', action='version', version=f'pycpp {VERSION}')
    commands = cli.add_subparsers(dest='action', required=True)
    for action, description in (
            ('init', 'create or refresh the project and set up PyCharm'),
            ('pack', 'build and check import-only files for teammates'),
            ('clear', 'remove the bridge and untouched starter pair, preserve your sources'),
            ('disable', 'pause generation and import without removing the bridge'),
            ('sync', 'refresh bindings and stubs without compiling')):
        parser = commands.add_parser(action, help=description)
        parser.add_argument('--package', default='cpp', help='package under this directory (default: cpp)')
        if action == 'init':
            parser.add_argument('--python', help='interpreter for the initial compilation database')
            parser.add_argument('--std', choices=('17', '20'))
            parser.add_argument('--adopt', action='store_true', help='use an existing source directory with api.hpp')
            parser.add_argument('--no-ide', action='store_true', help='skip PyCharm plugin setup')
        if action == 'pack':
            parser.add_argument('--python', action='append', help='target CPython (repeat for additional ABIs)')
        if action == 'clear':
            parser.add_argument('--dry-run', action='store_true', help='list files without changing them')
            parser.add_argument('--keep-sources', action='store_true', help='also keep untouched starter sources')
    opts = cli.parse_args()
    if not opts.package.isidentifier() or keyword.iskeyword(opts.package):
        cli.error('package must be a Python identifier')
    pkg = Path.cwd()/opts.package
    try:
        check_paths(pkg)
        if opts.action == 'init':
            init(pkg, opts)
        elif opts.action == 'pack':
            pack(pkg, opts.python)
        elif opts.action == 'clear':
            clear(pkg, opts.dry_run, opts.keep_sources)
        elif opts.action == 'disable':
            if not matches(pkg/'__init__.py', ENTRY) or not (pkg/'tools/runtime.py').is_file():
                cli.error('not a pycpp package')
            (pkg/'tools/pycpp.json').unlink(missing_ok=True)
            print(f'Disabled {pkg}. Sources kept. Re-enable with pycpp init.')
        else:
            prepare(pkg, 'sync')
    except (OSError, ImportError, ValueError, subprocess.CalledProcessError) as e:
        sys.exit(f'pycpp: {e}')
