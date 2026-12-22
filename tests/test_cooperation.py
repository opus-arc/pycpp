"""Native classes through the real PyCpp CLI, editor sync and fresh Python processes."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI = os.environ.get('PYCPP_BIN', 'pycpp')
PY = (sys.executable, '-BS', '-c')


class Cooperation(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(prefix='pycpp cooperation ')
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        (self.root/'.idea').mkdir()

    def call(self, *args, fail=False):
        p = subprocess.run(args, cwd=self.root, capture_output=True, text=True, timeout=180)
        self.assertEqual(p.returncode != 0, fail, (args, p.stdout, p.stderr))
        return p.stdout + p.stderr

    def counter(self, folder='.', step=1):
        self.call(CLI, 'init', folder, '--package', 'cpp', '--no-ide', '--python', sys.executable)
        pkg = self.root/folder/'cpp'
        (pkg/'api.hpp').write_text('class Counter { int value = 0; public: int add(int n); };\n')
        (pkg/'api.cpp').write_text('#include "api.hpp"\n'
                                   f'int Counter::add(int n) {{ return value += {step} * n; }}\n')
        return pkg

    def test_same_interpreter_via_symlink(self):
        pkg = self.counter()
        alias = self.root/'python-alias'
        alias.symlink_to(sys.executable)
        log = pkg/'tools/cache/events.jsonl'
        start = len(log.read_text().splitlines())
        for exe in (alias, sys.executable):
            self.call(str(exe), '-BS', '-c', 'import cpp; assert cpp.Counter().add(2)==2')
        events = [json.loads(line)['event'] for line in log.read_text().splitlines()[start:]]
        self.assertEqual(events, ['generate', 'build'])

    def test_concurrent_first_import_and_sync(self):
        pkg = self.counter()
        log = pkg/'tools/cache/events.jsonl'
        start = len(log.read_text().splitlines())
        check = (*PY, 'import cpp; a=cpp.Counter(); assert a.add(3)==3 and a.add(4)==7')
        jobs = [check, (CLI, 'sync'), check, (CLI, 'sync')]
        with ThreadPoolExecutor(max_workers=len(jobs)) as pool:
            results = [pool.submit(self.call, *args) for args in jobs]
            for result in results:
                result.result()
        events = [json.loads(line)['event'] for line in log.read_text().splitlines()[start:]]
        self.assertEqual(events, ['generate', 'build'])
        stub = pkg/'__init__.pyi'
        self.assertIn('class Counter:', stub.read_text())
        self.assertIn('def add(self, /, n: int) -> int:', stub.read_text())
        before = log.read_bytes(), stub.stat().st_mtime_ns
        self.call(CLI, 'sync')
        self.call(*check)
        self.assertEqual(before, (log.read_bytes(), stub.stat().st_mtime_ns))

    def test_rename_reject_recover_remove(self):
        pkg = self.counter()
        h, c = pkg/'api.hpp', pkg/'api.cpp'
        stub, binding = pkg/'__init__.pyi', pkg/'tools/cache/bindings.cpp'
        self.call(*PY, 'import cpp; assert cpp.Counter().add(3)==3')
        old = stub.read_bytes(), binding.read_bytes()
        fixed = h.read_text().replace('add', 'bump')
        h.write_text(fixed.replace('int n)', 'int n'))
        self.assertIn('api.hpp', self.call(CLI, 'sync', fail=True))
        self.assertIn('api.hpp', self.call(*PY, 'import cpp', fail=True))
        self.assertEqual(old, (stub.read_bytes(), binding.read_bytes()))
        h.write_text(fixed)
        c.write_text(c.read_text().replace('add', 'bump'))
        self.call(CLI, 'sync')
        self.assertNotIn('def add(', stub.read_text())
        self.assertIn('def bump(', stub.read_text())
        self.call(*PY, 'import cpp; a=cpp.Counter(); assert not hasattr(a,"add") and a.bump(5)==5')
        h.write_text('class Counter {};\n')
        c.write_text('#include "api.hpp"\n')
        self.call(*PY, 'import cpp; assert not hasattr(cpp.Counter(), "bump")')
        self.assertNotIn('def bump(', stub.read_text())

    def test_independent_classes_pack_clear(self):
        left, right = self.counter('left'), self.counter('right', step=2)
        a, b = 'from left import cpp as a', 'from right import cpp as b'
        check = ('assert a.Counter is not b.Counter; '
                 'assert a.Counter().add(6)==6 and b.Counter().add(6)==12')
        for first, second in ((a, b), (b, a)):
            self.call(*PY, '; '.join((first, second, check)))
        src = {p: p.read_bytes() for p in (left/'api.hpp', left/'api.cpp')}
        self.call(CLI, 'pack', 'left', '--python', sys.executable)
        self.assertTrue(list(left.glob('_native.*.so')))
        self.call(CLI, 'clear', 'left')
        self.assertEqual(src, {p: p.read_bytes() for p in src})
        self.assertFalse(list(left.glob('_native.*.so')))
        self.assertFalse((left/'__init__.pyi').exists())
        self.assertTrue((right/'tools/pycpp.json').is_file())
        self.call(*PY, 'from right import cpp; assert cpp.Counter().add(4)==8')

    def test_signature_edits_and_implementation_failure(self):
        pkg = self.counter()
        header, source, stub = pkg/'api.hpp',pkg/'api.cpp',pkg/'__init__.pyi'
        self.call(*PY,'import cpp; assert cpp.Counter().add(n=2)==2')
        before = stub.stat().st_mtime_ns
        source.write_text(source.read_text().replace('1 * n','3 * n'))
        self.call(*PY,'import cpp; assert cpp.Counter().add(n=2)==6')
        self.assertEqual(before,stub.stat().st_mtime_ns)
        header.write_text('class Counter { public: int bump(int x, int delta=2); };')
        source.write_text('#include "api.hpp"\nint Counter::bump(int x,int delta){return x+delta;}')
        self.call(CLI,'sync')
        self.assertIn('def bump(self, /, x: int, delta: int = 2)',stub.read_text())
        self.call(*PY,'import cpp; assert cpp.Counter().bump(delta=1,x=3)==4')
        valid = (stub.read_bytes(),next(pkg.glob('_native*.so')).read_bytes())
        source.write_text('#include "api.hpp"\nint Counter::bump(int x,int delta){ return missing; }')
        self.assertIn('missing',self.call(*PY,'import cpp',fail=True))
        self.assertEqual(valid,(stub.read_bytes(),next(pkg.glob('_native*.so')).read_bytes()))
        header.write_text('class Counter { public: int bump(; };')
        self.call(CLI,'sync',fail=True)
        self.call(*PY,'import cpp',fail=True)
        self.assertEqual(valid[0],stub.read_bytes())
        header.write_text('class Counter { public: int bump() {return 9;} };')
        source.write_text('#include "api.hpp"\n')
        self.call(*PY,'import cpp; assert cpp.Counter().bump()==9')
        self.assertIn('def bump(self, /)',stub.read_text())
