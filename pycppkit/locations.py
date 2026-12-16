"""Keep packages in their natural Python directories. No project scan or sys.path edit."""
import ctypes
import errno
import hashlib
import json
import keyword
import os
from pathlib import Path
import shutil
import subprocess
import sys

from .project import OWNER, build_output, check_paths, lock_for_clear, read_json, template, validate_init
from .runtime import write


def project_root(cwd):
    # A subpackage may have its own pyproject.toml. Prefer the IDE/VCS boundary.
    fallback = None
    for d in (cwd, *cwd.parents):
        if (d/'.idea').is_dir() or (d/'.git').exists():
            return d
        if fallback is None and (d/'pyproject.toml').is_file():
            fallback = d
    return fallback or cwd


def destination(root, path, name):
    raw = Path(path).expanduser()
    # macOS exposes /tmp and /var as aliases of /private/tmp and /private/var.
    if raw.is_absolute() and not raw.is_relative_to(root):
        if str(raw).startswith(('/tmp/', '/var/')):
            raw = Path('/private')/raw.relative_to('/')
    raw = Path.cwd()/raw
    here = root
    if not raw.is_relative_to(root):
        raise ValueError(f'Choose a directory inside {root}.')
    for part in raw.relative_to(root).parts:
        if part == '..':
            if here == root:
                raise ValueError(f'Cannot leave project {root}.')
            here = here.parent
            continue
        if part in ('.git', '.idea', '__pycache__') or '\n' in part or '\r' in part:
            raise ValueError(f'Invalid destination component: {part!r}')
        here /= part
        if here.is_symlink() or (here.exists() and not here.is_dir()):
            raise ValueError(f'Expected a directory, not a file or symlink: {here}')
        if (here/'.git').exists() or (here/'.idea').is_dir():
            raise ValueError(f'Nested project at {here}. Run pycpp in that project instead.')
    pkg = here if here != root and here.name == name else here/name
    if (pkg/'.git').exists() or (pkg/'.idea').is_dir():
        raise ValueError(f'Destination is a separate project: {pkg}')
    for parent in pkg.relative_to(root).parents:
        if parent != Path('.') and (root/parent/'tools/cache/owner.json').is_file():
            raise ValueError('Do not nest a PyCpp package inside another one.')
    check_paths(pkg)
    return pkg


def index_dir(root):
    key = hashlib.sha256(str(root).encode()).hexdigest()
    return Path.home()/'Library/Application Support/PyCpp/projects'/key


def record_path(root, pkg):
    rel = str(pkg.relative_to(root))
    return index_dir(root)/hashlib.sha256(rel.encode()).hexdigest()


def remember(root, pkg):
    # Root packages are discovered directly, including all 1.1 installations.
    if pkg.parent != root:
        path = record_path(root, pkg)
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        write(path, str(pkg.relative_to(root)))


def forget(root, pkg):
    if pkg.parent != root:
        path = record_path(root, pkg)
        if path.is_file() and not path.is_symlink() and path.read_text() == str(pkg.relative_to(root)):
            path.unlink()
            try:
                path.parent.rmdir()
            except OSError as exc:
                if exc.errno not in (errno.ENOTEMPTY, errno.ENOENT, errno.EEXIST):
                    raise


def registered(root):
    """Read only per-user records for this project. Never follow an indexed link."""
    directory = index_dir(root)
    if directory.is_dir():
        for entry in directory.iterdir():
            if entry.is_symlink() or not entry.is_file():
                continue
            rel = Path(entry.read_text())
            if not rel.name.isidentifier() or rel.is_absolute() or '..' in rel.parts or len(rel.parts) < 2:
                continue
            pkg = root/rel
            if record_path(root, pkg) == entry and (pkg/'tools/cache/owner.json').is_file():
                yield pkg


def managed_packages(root):
    candidates = set(registered(root))
    candidates.update(d for d in root.iterdir() if d.name.isidentifier() and d.is_dir() and not d.is_symlink())
    for pkg in sorted(candidates):
        if read_json(pkg/'tools/cache/owner.json').get('owner') != OWNER:
            continue
        try:
            destination(root, pkg, pkg.name)
        except ValueError:
            continue
        yield pkg


def list_packages(root):
    packages = list(managed_packages(root))
    for pkg in packages:
        state = "enabled" if (pkg/'tools/pycpp.json').is_file() else "disabled"
        print(f'{pkg.relative_to(root)}  [{state}]  {import_hint(root, pkg)}')
    if not packages:
        print("No managed PyCpp packages.")


def locate(root, name, path=None):
    if path is not None or Path.cwd() != root:
        if not name and path:
            # A full path printed by ls also selects a custom package name.
            leaf = Path(path).name
            if leaf.isidentifier() and not keyword.iskeyword(leaf):
                exact = destination(root, path, leaf)
                if read_json(exact/'tools/cache/owner.json').get('owner') == OWNER:
                    return exact
        return destination(root, path or '.', name or 'cpp')
    candidates = [pkg for pkg in managed_packages(root) if not name or pkg.name == name]
    if len(candidates) > 1:
        raise ValueError('Multiple packages. Choose a source path from pycpp ls: ' +
                         ', '.join(str(f.relative_to(root)) for f in sorted(candidates)))
    if candidates:
        return candidates[0]
    return destination(root, '.', name or 'cpp')


def import_hint(root, pkg):
    if pkg.parent == root:
        return f'import {pkg.name}'
    parts = pkg.parent.relative_to(root).parts
    hint = f'import {pkg.name} beside the package'
    if all(x.isidentifier() and not keyword.iskeyword(x) for x in parts):
        hint += f' · from {".".join(parts)} import {pkg.name} at project root'
    return hint


def rename_exclusive(src, target):
    # macOS renamex_np(RENAME_EXCL) also refuses an empty target created during the move.
    rename = ctypes.CDLL(None, use_errno=True).renamex_np
    rename.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_uint)
    if rename(os.fsencode(src), os.fsencode(target), 0x00000004):
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), str(target))


def move(root, src, target, opts):
    if not src.is_dir() or validate_init(src, False) != 'update':
        raise ValueError(f'No development package at {src}. Use pycpp ls, then pycpp move SOURCE DESTINATION.')
    cache = src/'tools/cache'
    if read_json(cache/'owner.json').get('owner') != OWNER or not (src/'tools/pycpp.json').is_file():
        raise ValueError('Run pycpp init on the source package first.')
    if src == target:
        print(f'Already at {src}')
        return
    if target.is_relative_to(src) or src.is_relative_to(target):
        raise ValueError('Source and target cannot contain one another.')
    for path in (target, target.with_suffix('.py')):
        if path.exists() or path.is_symlink():
            raise ValueError(f'Destination exists: {path}. No files moved. Choose another directory.')
    if (src/'.git').exists():
        raise ValueError('Refusing to move a separate Git checkout.')
    if Path.cwd().is_relative_to(src):
        raise ValueError('Run move from outside the source package.')
    with lock_for_clear(src):
        # CMake --fresh owns CMakeFiles. Never clear an unrecognized file there.
        build = cache/'build'
        for file in (build/'CMakeFiles').rglob('*'):
            if file.is_symlink() or (file.is_file() and not build_output(file.relative_to(build))):
                raise ValueError(f'Unexpected CMake cache entry. Preserve it before moving: {file}')
        if (build/'CMakeFiles').is_symlink():
            raise ValueError('Refusing linked CMake cache.')
        previous = cache/'configured.json'
        if previous.is_symlink():
            raise ValueError('Refusing linked build configuration.')
        py = opts.python
        if not py and previous.is_file():
            info = json.loads(previous.read_text())
            if not isinstance(info, list) or len(info) < 3 or not isinstance(info[2], str):
                raise ValueError('Invalid build configuration. Specify --python.')
            py = info[2]
        py = py or shutil.which('python') or shutil.which('python3') or sys.executable
        if opts.dry_run:
            print(f'Would move {src} -> {target}')
            return
        if not opts.no_ide:
            from .pycharm import setup
            setup()
        target.parent.mkdir(parents=True, exist_ok=True)
        rename_exclusive(src, target)
        try:
            # Recreate the compilation database at its final path, without compiling.
            # This process already holds the package lock, so call build directly.
            subprocess.run([py, '-I', '-c',
                            'import json,runpy,sys; from pathlib import Path; '
                            'p=Path(sys.argv[1]); t=p/"tools"; '
                            'runpy.run_path(str(t/"runtime.py"))["build"]('
                            'p,json.loads((t/"pycpp.json").read_text()),True)', str(target)], check=True)
            # Migrate the verified 1.1 loader so moved packages can coexist in one process.
            write(target/'tools/runtime.py', template('runtime.py').read_bytes())
            remember(root, target)
            forget(root, src)
        except BaseException:
            rename_exclusive(target, src)
            # Force a fresh configuration before the next import after a partial CMake run.
            previous.unlink(missing_ok=True)
            forget(root, target)
            raise
    print(f'Moved {src} -> {target} · {import_hint(root, target)}')
    print('Check imports and Git status. Run your program or pycpp pack before sharing.')
