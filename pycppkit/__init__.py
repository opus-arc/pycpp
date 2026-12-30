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

from .project import (ENTRY, PUBLIC_ENTRY, INNER_ENTRY, BRIDGE, BRIDGE_FILES, binary_rules,
                      local_file, read_json, clear, check_paths, install_files, matches,
                      select_rules, validate_init)
from .runtime import digest, outputs, prepare, tools_dir
from .locations import destination, forget, import_hint, initialization, list_packages, locate, move, project_root, remember

VERSION = '2.4.0'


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


def init(root, pkg, opts, bridge=False):
    kind = validate_init(pkg, opts.adopt, bridge)
    rules = select_rules(pkg, bridge, opts.share_sources)
    import pybind11
    sdk = output('/usr/bin/xcrun', '--show-sdk-path')
    clang = output('/usr/bin/xcrun', '-f', 'clang++')
    lib = Path(clang).parents[1]/'lib/libclang.dylib'
    config = pkg/('_pycpp' if bridge else 'tools')/'pycpp.json'
    old = json.loads(config.read_text()) if config.exists() else {}
    std = opts.std or old.get('std', '20')
    cmake, ninja = brew_tool('cmake'), brew_tool('ninja')
    if not (cmake and ninja and lib.is_file()):
        raise ValueError('Requires Apple command line tools with libclang, CMake >= 3.24 and Ninja.')
    py = opts.python or shutil.which('python') or shutil.which('python3') or sys.executable
    output(py, '-I', '-c', 'import sys; assert sys.version_info >= (3, 9), "Python 3.9+ required"')
    generator = hashlib.sha256((std + clang + sdk + output(clang, '--version')).encode())
    for file in ('generate.py', 'native.py', 'native.hpp', 'bulk.hpp', 'references.hpp',
                 'members.hpp', 'containers.hpp', 'adaptors.hpp', 'values.hpp', 'science.hpp',
                 'text.hpp', 'span.hpp', 'vector_buffer.hpp', 'callback.hpp', 'pycpp.hpp'):
        generator.update(Path(__file__).with_name(file).read_bytes())
    version = generator.hexdigest()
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
    pkg.parent.mkdir(parents=True, exist_ok=True)
    install_files(pkg, kind, cfg, bridge, rules)
    remember(root, pkg)
    subprocess.run([py, '-I', str(tools_dir(pkg)/'runtime.py')], check=True)
    print(f'{pkg} ready · C++{std} · {import_hint(root, pkg)} · {py}')
    check_git(pkg, strict=False)
    if rules == binary_rules(bridge):
        print('Back up local C++ sources separately. Run pycpp pack before sharing.')
    elif rules is None:
        print('Custom Git rules unchanged. Run pycpp pack and review git status -uall before sharing.')
    else:
        print('Sources are shared by default. Run pycpp pack and review git status -uall before sharing.')


def package_files(pkg, bridge):
    for root, dirs, files in os.walk(pkg):
        folder = Path(root)
        for d in dirs[:]:
            name = str((folder/d).relative_to(pkg))
            if d == '.git' or local_file(name, bridge) or (folder/d).is_symlink():
                dirs.remove(d)
                if (folder/d).is_symlink():
                    yield name
        for f in files:
            yield str((folder/f).relative_to(pkg))


def check_git(pkg, strict):
    if not shutil.which('git'):
        return
    git = ['git', '-C', str(pkg)]
    if subprocess.run([*git, 'rev-parse', '--is-inside-work-tree'], capture_output=True).returncode:
        return
    def paths(*args):
        data = subprocess.check_output([*git, 'ls-files', '-z', *args, '--', '.'])
        return set(os.fsdecode(data).split('\0')) - {''}

    tracked = paths('--cached')
    visible = tracked | paths('--others', '--exclude-standard')
    bridge = outputs(pkg) != pkg
    def local(name):
        if name == '.clangd':
            return matches(pkg/name, (BRIDGE_FILES if bridge else BRIDGE)[name])
        return local_file(name, bridge)
    out = outputs(pkg)
    shared = {'.gitignore', '__init__.py'}
    shared.update(str((out/n).relative_to(pkg)) for n in ('__init__.py', '__init__.pyi'))
    if matches(pkg/'.gitignore', binary_rules(bridge)):
        shared.update(str(p.relative_to(pkg)) for p in out.glob('_native.cpython-*-darwin.so')
                      if re.fullmatch(r'_native\.cpython-3\d+t?-darwin\.so', p.name))
        # A retired ABI can still be in the index until the next git add -A.
        leaks = {n for n in visible - shared if os.path.lexists(pkg/n)}
    else:
        shared.update(n for n in package_files(pkg, bridge) if not local(n))
        shared.add('pycpp-bridge.hpp' if bridge else 'api.hpp')
        leaks = {n for n in visible if local(n)}
    request = b''.join(os.fsencode(n) + b'\0' for n in sorted(shared | leaks))
    result = subprocess.run([*git, 'check-ignore', '-v', '--no-index', '-z', '--stdin'],
                            input=request, capture_output=True)
    if result.returncode not in (0, 1):
        raise ValueError(os.fsdecode(result.stderr))
    parts = iter(os.fsdecode(result.stdout).split('\0'))
    rules = {n: f'{src}:{line} ({pattern})' for src, line, pattern, n in zip(parts, parts, parts, parts)
             if not pattern.startswith('!')}
    issues = []
    for n in sorted(leaks):
        reason = rules.get(n, 'no active exclusion')
        fix = 'review and untrack with git rm --cached' if n in tracked else 'restore the package ignore rule'
        issues.append(f'Local development file {pkg/n} [{reason}]. {fix} {n!r}.')
    for n in sorted(shared):
        if not os.path.lexists(pkg/n):
            issues.append(f'Missing {pkg/n}. Restore the file before packing.')
        elif n in rules or n not in visible:
            issues.append(f'Hidden shared file {pkg/n} [{rules.get(n, "check parent Git rules")}]. '
                          'Adjust the indicated rule or its parent directory.')
    if issues:
        note = '\n'.join(issues[:16]) + '\nReview git status -uall. The index was not changed.'
        if strict:
            raise ValueError(note)
        print('Warning: ' + note, file=sys.stderr)


def check_delivery(pkg):
    tools, out = tools_dir(pkg), outputs(pkg)
    bridge = out != pkg
    if bridge and not matches(out/'__init__.py', INNER_ENTRY):
        raise ValueError(f'Missing or changed {out}/__init__.py. Restore it before packing.')
    for path in (pkg/'.gitignore', pkg/('pycpp-bridge.hpp' if bridge else 'api.hpp'), out/'__init__.pyi'):
        if not path.is_file() or path.is_symlink():
            raise ValueError(f'Missing or unexpected {path}. Run pycpp init after restoring sources.')
    state = read_json(tools/'cache/generation.json')
    if state.get('stub') != digest(out/'__init__.pyi'):
        raise ValueError(f'Unverified stub {out}/__init__.pyi. Restore the generated file or run sync.')
    for name in package_files(pkg, bridge):
        p = pkg/name
        if p.suffix in ('.so', '.dylib', '.pyd') and (p.is_symlink() or p.parent != out
                or not re.fullmatch(r'_native\.cpython-3\d+t?-darwin\.so', p.name)):
            raise ValueError(f'Unverified extension {p}. Move it aside before sharing.')


def pack(pkg, interpreters):
    out_dir = outputs(pkg)
    if not matches(pkg/'__init__.py', ENTRY if out_dir == pkg else PUBLIC_ENTRY) or not (tools_dir(pkg)/'pycpp.json').is_file():
        raise ValueError('Run pycpp init in your source checkout first.')
    check_delivery(pkg)
    for py in interpreters or [shutil.which('python') or shutil.which('python3') or sys.executable]:
        subprocess.run([py, '-I', '-c',
                        'import sys,importlib; sys.path.insert(0,sys.argv[2]); '
                        'importlib.import_module(sys.argv[1])', pkg.name, str(pkg.parent)], check=True)
    check_delivery(pkg)
    check_git(pkg, strict=True)
    files = json.loads((tools_dir(pkg)/'cache/exports.json').read_text())['files']
    if not files:
        raise ValueError('No verified extension. Rebuild the required interpreters.')
    for module in out_dir.glob('_native.cpython-*-darwin.so'):
        if module.is_symlink() or not module.is_file() or files.get(module.name) != digest(module):
            raise ValueError(f'Unverified extension {module}. Move it aside before sharing.')
    for name, sha in sorted(files.items()):
        if not re.fullmatch(r'_native\.cpython-3\d+t?-darwin\.so', name) or digest(out_dir/name) != sha:
            raise ValueError('Exported builds changed or missing. Rebuild all required interpreters.')
        print(f'{out_dir/name}  sha256={sha}')


def main():
    cli = argparse.ArgumentParser(description='Use C++ from Python in the current project.')
    cli.add_argument('--version', action='version', version=f'pycpp {VERSION}')
    commands = cli.add_subparsers(dest='action', required=True)
    commands.add_parser('ls', help='list managed packages in this project')
    for action, description in (
            ('init', 'create or refresh the project and set up PyCharm'),
            ('move', 'move a development package inside this project'),
            ('pack', 'build and check sources and Python deliverables for teammates'),
            ('clear', 'remove generated files and untouched starters, preserve your sources'),
            ('disable', 'pause generation and import without removing the bridge'),
            ('sync', 'refresh bindings and stubs without compiling')):
        parser = commands.add_parser(action, help=description)
        parser.add_argument('--package', help='select a package by name, or create a classic package with init')
        if action == 'init':
            parser.add_argument('path', nargs='?', metavar='NAME', help='create an importable package, or refresh its path')
            parser.add_argument('parent', nargs='?', metavar='PARENT', help='create PARENT/NAME inside this project')
        elif action == 'move':
            parser.add_argument('path', nargs='?', metavar='SOURCE', help='source folder or package path')
            parser.add_argument('destination', metavar='DESTINATION', help='target folder or package path')
        else:
            parser.add_argument('path', nargs='?', metavar='PATH', help='parent folder or package path')
        if action in ('init', 'move'):
            parser.add_argument('--python', help='interpreter for the compilation database')
            parser.add_argument('--no-ide', action='store_true', help='skip PyCharm plugin setup')
        if action in ('move', 'clear'):
            parser.add_argument('--dry-run', action='store_true', help='preview without changing files')
        if action == 'init':
            parser.add_argument('--std', choices=('17', '20'))
            parser.add_argument('--adopt', action='store_true', help='adopt a source folder or classic api.hpp package')
            sharing = parser.add_mutually_exclusive_group()
            sharing.add_argument('--share-sources', action='store_true', default=None,
                                 help='include editable sources in Git (default for new packages)')
            sharing.add_argument('--binary-only', dest='share_sources', action='store_false',
                                 help='keep editable sources local using the managed Git rules')
        if action == 'pack':
            parser.add_argument('--python', action='append', help='target CPython (repeat for additional ABIs)')
        if action == 'clear':
            parser.add_argument('--keep-sources', action='store_true', help='also keep untouched starter sources')
    opts = cli.parse_args()
    try:
        root = project_root(Path.cwd())
        if opts.action == 'ls':
            return list_packages(root)
        if opts.package is not None and (not opts.package.isidentifier() or keyword.iskeyword(opts.package)):
            cli.error('package must be a Python identifier')
        if opts.action == 'init':
            pkg, bridge = initialization(root, opts)
        else:
            pkg = locate(root, opts.package, opts.path)
        check_paths(pkg)
        if opts.action == 'init':
            init(root, pkg, opts, bridge)
        elif opts.action == 'move':
            target = destination(root, opts.destination, pkg.name)
            move(root, pkg, target, opts)
            if not opts.dry_run:
                check_git(target, strict=False)
        elif opts.action == 'pack':
            pack(pkg, opts.python)
        elif opts.action == 'clear':
            clear(pkg, opts.dry_run, opts.keep_sources)
            if not opts.dry_run:
                forget(root, pkg)
        elif opts.action == 'disable':
            entry = ENTRY if outputs(pkg) == pkg else PUBLIC_ENTRY
            if not matches(pkg/'__init__.py', entry) or not (tools_dir(pkg)/'runtime.py').is_file():
                cli.error('not a pycpp package')
            (tools_dir(pkg)/'pycpp.json').unlink(missing_ok=True)
            print(f'Disabled {pkg}. Sources kept. Re-enable with pycpp init.')
        else:
            prepare(pkg, 'sync')
    except (OSError, ImportError, ValueError, subprocess.CalledProcessError) as e:
        sys.exit(f'pycpp: {e}')
