"""End-to-end tests of named packages, including source-free distribution."""
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

CLI = os.environ.get('PYCPP_BIN', 'pycpp')
PY = (sys.executable, '-BS', '-c')
SETUP = ('--no-ide', '--python', sys.executable)
HEADER = 'pycpp-bridge.hpp'


class Bridge(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory(prefix='pycpp bridge ')
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        (self.root/'.idea').mkdir()
        self.pkg = self.root/'example'
        self.bridge = self.pkg/HEADER
        self.tools = self.pkg/'_pycpp'
        self.stub = self.tools/'__init__.pyi'

    def call(self, *args, fail=False, cwd=None):
        p = subprocess.run(args, cwd=cwd or self.root, capture_output=True, text=True, timeout=180)
        self.assertEqual(p.returncode != 0, fail, (args, p.stdout, p.stderr))
        return p.stdout + p.stderr

    def init(self, *args, **kwargs):
        return self.call(CLI, 'init', 'example', *args, *SETUP, **kwargs)

    def test_direct_includes_sources_and_recovery(self):
        self.init()
        self.assertTrue(self.bridge.exists())
        self.assertFalse((self.pkg/'cpp').exists())
        self.assertTrue(self.stub.is_file())
        sub = self.pkg/'src'
        sub.mkdir()
        hidden = sub/'detail.hpp'
        hidden.write_text('#pragma once\ninline int secret() { return 12; }\n')
        public = sub/'node.hpp'
        public.write_text('#pragma once\n#include "detail.hpp"\n'
                          'class Node { public: int value() const { return secret(); } };\n')
        free = self.pkg/'ops.hpp'
        free.write_text('#pragma once\nint square(int x);\n'
                        'inline double gain(double x, double g=0.5) { return x*g; }\n')
        (self.pkg/'api_private.hpp').write_text('struct NotPublic {};\n')
        self.bridge.write_text('#include "./src/node.hpp"\n#include "ops.hpp"\n'
                               '#if 0\n#include "api_private.hpp"\n#endif\n')
        self.call(CLI, 'sync', 'example')
        self.assertIn('def gain(x: float, g: float = 0.5) -> float:', self.stub.read_text())
        self.assertNotIn('secret', self.stub.read_text())
        self.assertNotIn('NotPublic', self.stub.read_text())
        stamp = self.stub.stat().st_mtime_ns
        source = sub/'square.cc'
        source.write_text('#include "ops.hpp"\nint square(int x) { return x*x; }\n')
        self.call(*PY, 'import example as e; assert e.Node().value()==12 and e.gain(x=8)==4 '
                  'and e.square(3)==9 and not hasattr(e,"secret")')
        source.write_text('int square(int x) { return x*x+1; }\n')
        self.call(*PY, 'import example as e; assert e.square(3)==10')
        self.assertEqual(self.stub.stat().st_mtime_ns, stamp)
        hidden.write_text('#pragma once\ninline int secret() { return 13; }\n')
        self.bridge.write_text(self.bridge.read_text() + '#include "src/detail.hpp"\n')
        self.call(*PY, 'import example as e; assert e.Node().value()==e.secret()==13')
        marker = self.stub.read_bytes()
        self.bridge.write_text('#include "./later.hpp"\n')
        self.assertIn('later.hpp', self.call(CLI, 'sync', 'example', fail=True))
        self.assertIn('later.hpp', (self.tools/'cache/watch.txt').read_text().splitlines())
        self.call(*PY, 'import example', fail=True)
        self.assertEqual(self.stub.read_bytes(), marker)
        (self.pkg/'later.hpp').write_text('inline int later() {return 5;}\n')
        self.call(*PY, 'import example as e; assert e.later()==5 and not hasattr(e,"Node")')
        self.bridge.unlink()
        source.write_text('#include "pycpp-bridge.hpp"\n')
        self.init()
        self.assertFalse(self.bridge.exists())
        self.call(*PY, 'import example as e; assert not hasattr(e,"later")')
        self.assertNotIn('def ', self.stub.read_text())
        self.bridge.write_text('#include "src/node.hpp"\n')
        self.call(*PY, 'import example as e; assert e.Node().value()==13')
        self.assertNotIn('later', self.stub.read_text())

    def test_failed_build_keeps_published_interface(self):
        self.init()
        h = self.pkg/'score.hpp'
        self.bridge.write_text('#include "score.hpp"\n')
        h.write_text('inline int first() { return 1; }\n')
        self.call(*PY, 'import example; assert example.first() == 1')
        previous = self.stub.read_bytes()
        module = next(self.tools.glob('_native.*.so'))
        binary = module.read_bytes()
        h.write_text('int missing();\n')
        self.assertIn('missing', self.call(*PY, 'import example', fail=True))
        self.assertEqual(previous, self.stub.read_bytes())
        self.assertEqual(binary, module.read_bytes())
        h.write_text('inline int ready() { return 2; }\n')
        self.call(*PY, 'import example; assert example.ready() == 2')
        self.assertIn('def ready(', self.stub.read_text())

    def test_public_field_diagnostic_and_internal_type(self):
        self.init()
        stub = self.stub.read_bytes()
        detail = self.pkg/'storage.hpp'
        detail.write_text('#pragma once\nstruct State { int count = 0; State *parent = nullptr; };\n')
        self.bridge.write_text('#include "storage.hpp"\n')
        error = self.call(CLI, 'sync', 'example', fail=True)
        self.assertIn('storage.hpp:2:', error)
        self.assertIn('public data member State::parent', error)
        self.assertIn('separate header', error)
        self.assertEqual(self.stub.read_bytes(), stub)
        api = self.pkg/'counter.hpp'
        api.write_text('#include "storage.hpp"\nclass Counter { State state; public: '
                       'int tick() { return ++state.count; } };\n')
        self.bridge.write_text('#include "counter.hpp"\n')
        self.call(*PY, 'import example; c = example.Counter(); '
                  'assert c.tick() == 1 and c.tick() == 2 and not hasattr(example, "State")')
        self.assertIn('class Counter:', self.stub.read_text())
        self.assertNotIn('State', self.stub.read_text())
        self.assertIn('storage.hpp', (self.tools/'cache/watch.txt').read_text().splitlines())

    def test_parent_move_coexistence_and_clear(self):
        self.init('a')
        self.init('b')
        for i, folder in enumerate(('a', 'b')):
            pkg = self.root/folder/'example'
            (pkg/HEADER).write_text(f'inline int identity() {{return {i};}}\n')
        self.assertIn('Multiple', self.call(CLI, 'clear', 'example', fail=True))
        self.call(*PY, 'from a import example as x; from b import example as y; '
                  'assert (x.identity(),y.identity())==(0,1)')
        self.call(CLI, 'move', 'a/example', 'nested/src', *SETUP)
        listing = self.call(CLI, 'ls')
        self.assertIn('nested/src/example', listing)
        self.assertIn('from nested.src import example', listing)
        self.assertEqual(listing.count('name=example'), 2)
        self.call(*PY, 'from nested.src import example as x; assert x.identity()==0')
        self.call(CLI, 'clear', 'b/example')
        self.call(CLI, 'disable', 'example')
        self.call(*PY, 'from nested.src import example', fail=True)
        self.init('nested/src')
        self.call(CLI, 'clear', 'example')
        leftovers = [p for p in self.root.rglob('*') if p.is_file()]
        self.assertEqual([p.name for p in leftovers], [HEADER]*2)
        self.assertIn('No managed', self.call(CLI, 'ls'))

    def test_existing_bridge_git_pack_and_clear(self):
        self.call('git', 'init', '-q')
        self.tools.mkdir(parents=True)
        self.bridge.write_text('#include "./user.hpp"\n')
        (self.pkg/'user.hpp').write_text('inline int answer() {return 42;}\n')
        self.init()
        self.call(CLI, 'pack', 'example', '--python', sys.executable)
        self.call('git', 'add', 'example')
        tracked = self.call('git', 'ls-files').splitlines()
        self.assertIn('example/user.hpp', tracked)
        self.assertIn('example/'+HEADER, tracked)
        self.assertFalse(any('/cache/' in f or f.endswith('runtime.py') for f in tracked))
        copy = self.root/'consumer'
        for file in tracked:
            (copy/file).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(self.root/file, copy/file)
        self.call(*PY, 'import example; assert example.answer()==42', cwd=copy)
        (self.tools/'my.txt').write_text('mine')
        self.call(CLI, 'clear', 'example')
        self.assertEqual(sorted(p.name for p in self.pkg.rglob('*') if p.is_file()),
                         sorted([HEADER, 'user.hpp', 'my.txt']))

    def test_initialization_safety(self):
        self.init('../outside', fail=True)
        self.init('dir with spaces')
        self.assertTrue((self.root/'dir with spaces/example'/HEADER).is_file())
        self.call(CLI, 'clear', 'dir with spaces/example')
        self.assertFalse((self.root/'dir with spaces/example').exists())
        self.pkg.mkdir()
        private = self.pkg/'__init__.py'
        private.write_text('mine = True')
        self.init('--adopt', fail=True)
        self.assertEqual(private.read_text(), 'mine = True')
        private.unlink()
        self.tools.symlink_to(self.root)
        self.init('--adopt', fail=True)
        self.tools.unlink()
        self.init()
        self.call(CLI, 'init', 'sub', 'example', *SETUP, fail=True)
        self.call(CLI, 'clear', 'example')
        self.assertFalse(self.pkg.exists())
