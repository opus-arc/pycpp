"""Standard library only. Shared by the CLI and the importing Python interpreter."""
import fcntl
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import sys
import sysconfig
import time


def write(path, data):
    if isinstance(data, str):
        data = data.encode()
    if path.is_file() and path.read_bytes() == data:
        return False
    import tempfile
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        f.write(data)
    os.replace(f.name, path)
    return True


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def record(cache, event, **details):
    with (cache / 'events.jsonl').open('a') as out:
        print(json.dumps(dict(at=time.time(), event=event, **details)), file=out)


BRIDGE_HEADER = 'pycpp-bridge.hpp'


def tools_dir(pkg):
    bridge = pkg / '_pycpp'
    if (bridge / 'cache/owner.json').is_file() or (bridge / 'pycpp.json').is_file():
        return bridge
    return pkg / 'tools'


def outputs(pkg):
    tools = tools_dir(pkg)
    return tools if tools.name == '_pycpp' else pkg


def inputs(pkg, deps):
    files = {pkg / f for f in deps}
    if tools_dir(pkg).name == '_pycpp':
        files.add(pkg / BRIDGE_HEADER)
    else:
        files.update([pkg / 'api.hpp', *pkg.glob('api_*.hpp')])
    return {str(p.relative_to(pkg)): digest(p) for p in sorted(files)}


def sync(pkg, cfg, via):
    """Caller holds the package lock. Recheck the input before publishing either file."""
    cache = tools_dir(pkg) / 'cache'
    marker = cache / 'generation.json'
    stub, cpp = outputs(pkg) / '__init__.pyi', cache / 'bindings.cpp'
    while True:
        old = json.loads(marker.read_text()) if marker.exists() else {}
        # Homebrew's opt symlink survives an upgrade. Detect its new tool
        # directory without starting a second interpreter on cache hits.
        try:
            installation = Path(cfg['tool']).parent.parent.stat().st_ino
        except FileNotFoundError:
            installation = None
        before = inputs(pkg, old.get('deps', []))
        if (not old.get('pending') and old.get('installation') == installation
                and old.get('inputs') == before and old.get('generator') == cfg['generator']
                and old.get('stub') == digest(stub) and old.get('cpp') == digest(cpp)):
            (cache / 'error.txt').unlink(missing_ok=True)
            return before, None
        started = time.time()
        # Keep the build interpreter isolated from PyCharm's multiprocess debugger.
        import subprocess
        p = subprocess.run(['/usr/bin/env', cfg['tool'], '-I', '-m', 'pycppkit.generate', str(pkg)],
                           capture_output=True, text=True)
        if before != inputs(pkg, old.get('deps', [])):
            record(cache, 'superseded')
            continue
        if p.returncode:
            error = p.stderr.strip() or p.stdout.strip() or f'generator exited {p.returncode}'
            write(cache / 'error.txt', error + '\n')
            record(cache, 'rejected', reason=error[:300])
            raise ImportError(error)
        new = json.loads(p.stdout)
        if inputs(pkg, new['deps']) != new['inputs']:
            continue
        for path, field in ((stub, 'stub'), (cpp, 'cpp')):
            if path.is_symlink() or (path.exists() and old.get(field) and old[field] != digest(path)):
                raise ImportError(f'pycpp: modified generated file {path}. Move it aside before syncing.')
        updated_cpp = write(cpp, new.pop('cpp'))
        text = new.pop('stub')
        # Explicit IDE sync still previews the interface without compiling.
        # An import only publishes a changed stub with a loadable extension.
        pending = via == 'load' and digest(stub) != hashlib.sha256(text.encode()).hexdigest()
        updated_stub = not pending and write(stub, text)
        write(cache / 'inputs.txt', '\n'.join(new['inputs']) + '\n')
        state = dict(new, generator=cfg['generator'], installation=installation,
                     pending=pending, stub=digest(stub), cpp=digest(cpp))
        write(marker, json.dumps(state, sort_keys=True))
        (cache / 'error.txt').unlink(missing_ok=True)
        record(cache, 'generate', via=via, start=started, stub=updated_stub, bindings=updated_cpp)
        if new['inputs'] == inputs(pkg, new['deps']):
            return new['inputs'], (stub, text, marker, state) if pending else None


def run(command, cache):
    import subprocess
    p = subprocess.run(command, capture_output=True, text=True)
    if p.returncode:
        record(cache, 'failed', command=command[0], code=p.returncode)
        raise ImportError('pycpp: ' + ' '.join(command) + '\n' + p.stdout + p.stderr)
    return p.stdout


def build_inputs(pkg, deps):
    # Content for our own sources, metadata for external include paths reported by Ninja.
    # Only descend into the enabled package, never traverse the build or the Python project.
    ignored = tools_dir(pkg).name
    local = {}
    for root, dirs, files in os.walk(pkg):
        dirs[:] = [d for d in dirs if not d.startswith('.') and d != '__pycache__'
                   and not (root == str(pkg) and d == ignored)]
        for name in files:
            if not name.startswith('.') and name.lower().endswith(('.cc', '.cpp', '.cxx', '.h', '.hh', '.hpp', '.hxx', '.inc', '.ipp')):
                path = Path(root) / name
                local[str(path)] = digest(path)
    external = hashlib.sha256()
    for path in deps:
        if path in local:
            continue
        try:
            st = os.stat(path)
            external.update(str((st.st_ino, st.st_size, st.st_mtime_ns)).encode())
        except FileNotFoundError:
            external.update(b'missing')
    return [local, external.hexdigest()]


def build(pkg, cfg, configure_only=False):
    tools = tools_dir(pkg)
    cache, out = tools / 'cache', tools / 'cache/build'
    cmake, ninja = cfg['cmake'], cfg['ninja']
    ext = sysconfig.get_config_var('EXT_SUFFIX')
    module = out / ('_native' + ext)
    # Homebrew may report opt or Cellar for the same interpreter with -I and -S.
    settings = dict(CMAKE_CXX_COMPILER=cfg['clang'], CMAKE_OSX_SYSROOT=cfg['sdk'],
                    CMAKE_MAKE_PROGRAM=ninja, PY_INCLUDE=os.path.realpath(sysconfig.get_path('include')),
                    PY_EXT=ext, BIND_INCLUDE=cfg['bind'], STD=cfg['std'])
    key = json.dumps([settings, str(pkg), os.path.realpath(sys.executable), sys.version,
                      digest(tools / 'options.cmake'),
                      digest(tools / 'CMakeLists.txt'), cfg['generator']], sort_keys=True)
    state = cache / 'configured.json'
    if not (out / 'build.ninja').exists() or not state.exists() or state.read_text() != key:
        start = time.time()
        run([cmake, '--fresh', '-S', str(tools), '-B', str(out), '-G', 'Ninja',
             *[f'-D{k}={v}' for k, v in settings.items()]], cache)
        write(state, key)
        record(cache, 'configure', start=start, abi=ext)
    if configure_only:
        return
    stamp = cache / 'success.json'
    old = json.loads(stamp.read_text()) if stamp.is_file() else {}
    deps = old.get('deps', [])
    before = build_inputs(pkg, deps)
    def tag():
        st = module.stat()
        return [module.name, st.st_ino, st.st_mtime_ns, digest(cache / 'bindings.cpp'), key]
    if module.is_file() and old.get('tag') == tag() and old.get('inputs') == before:
        return module
    stamp.unlink(missing_ok=True)
    start = time.time()
    log = run([ninja, '-C', str(out), '-j4', '-v'], cache)
    # On macOS dynamic_lookup must allow Python symbols, but must not hide missing C++ definitions.
    lines = run(['/usr/bin/nm', '-um', str(module)], cache).splitlines()
    missing = [x.strip() for x in lines if 'dynamically looked up' in x
               and not x.split(' (dynamically')[0].split()[-1].startswith(('_Py', '__Py'))]
    if missing:
        raise ImportError('pycpp: missing C++ implementation or library:\n' + '\n'.join(missing))
    if ' -c ' in log or ' -bundle ' in log:
        write(cache / 'last-build.txt', log)
        record(cache, 'build', start=start, compiles=log.count(' -c '), links=log.count(' -bundle '))
    if before != build_inputs(pkg, deps):
        return None
    lines = run([ninja, '-C', str(out), '-t', 'deps'], cache).splitlines()
    deps = sorted({line[4:] for line in lines if line.startswith('    /')})
    write(stamp, json.dumps(dict(tag=tag(), deps=deps, inputs=build_inputs(pkg, deps))))
    return module


def export(pkg, module):
    """Publish only successfully loaded binaries. Retire other ABIs when C++ changes."""
    tools = tools_dir(pkg)
    output = outputs(pkg)
    cache = tools/'cache'
    marker = cache/'exports.json'
    previous = json.loads(marker.read_text()) if marker.is_file() else {}
    state = json.loads((cache/'success.json').read_text())
    key = [state['inputs'][0], state['tag'][3], digest(tools/'options.cmake'),
           digest(tools/'CMakeLists.txt'), json.loads(state['tag'][4])[-1]]
    revision = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    files = previous.get('files', {})
    restored = previous.get('restored', {})
    target = output/module.name
    if target.is_symlink() or (target.exists() and digest(target) != files.get(target.name, restored.get(target.name))):
        raise ImportError(f'pycpp: unexpected or changed {target}. Move it aside before rebuilding.')
    if previous.get('revision') != revision:
        for p in output.glob('_native.cpython-*-darwin.so'):
            if p != target and p.name in files and not p.is_symlink() and digest(p) == files[p.name]:
                p.unlink()
        files = {}
    if module.name not in files or previous.get('tag') != state['tag'] or not target.exists():
        if write(target, module.read_bytes()):
            target.chmod(0o644)
        files[module.name] = digest(target)
        restored.pop(module.name, None)
        write(marker, json.dumps(dict(revision=revision, files=files, restored=restored, tag=state['tag']), sort_keys=True))


def prepare(pkg, mode='load'):
    tools = tools_dir(pkg)
    config = tools / 'pycpp.json'
    if not config.is_file():
        raise ImportError(f'Run pycpp init {pkg.name} in {pkg.parent} first')
    cache = tools / 'cache'
    with (cache / 'lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not config.is_file() or not (cache / 'lock').exists() or not os.path.samestat(
                os.fstat(lock.fileno()), (cache / 'lock').stat()):
            raise ImportError('pycpp: project was cleared or disabled')
        cfg = json.loads(config.read_text())
        while True:
            checked, pending = sync(pkg, cfg, mode)
            if mode == 'sync':
                return
            module = build(pkg, cfg, mode == 'configure')
            if mode == 'configure':
                return
            if module and checked == inputs(pkg, checked):
                # Give each extension a unique qualified module name.
                package = (__package__ or '').rpartition('.')[0] or pkg.name
                spec = importlib.util.spec_from_file_location(package + '._native', module)
                native = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(native)
                if pending:
                    stub, text, marker, state = pending
                    if stub.is_symlink() or digest(stub) != state['stub']:
                        raise ImportError(f'pycpp: modified generated file {stub} during build.')
                export(pkg, module)
                if pending:
                    write(stub, text)
                    state.update(stub=digest(stub), pending=False)
                    write(marker, json.dumps(state, sort_keys=True))
                return {k: v for k, v in vars(native).items() if not k.startswith('_')}


if __name__ == '__main__':
    prepare(Path(__file__).resolve().parents[1], 'configure')
