"""Run with a locally installed pycpp. Each test uses a disposable project."""
import fcntl
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

CLI = os.environ.get('PYCPP_BIN', 'pycpp')


class Project(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory(prefix='pycpp demo ')
        self.addCleanup(d.cleanup)
        self.root = Path(d.name)
        self.cpp = self.root/'cpp'

    def call(self, *args, cwd=None, fail=False, env=None):
        r = subprocess.run(args, cwd=cwd or self.root, capture_output=True, text=True, env=env)
        self.assertEqual(r.returncode != 0, fail, (args, r.stdout, r.stderr))
        return r.stdout + r.stderr

    def init(self, *extra, **kwargs):
        return self.call(CLI, 'init', '--no-ide', '--python', sys.executable, *extra, **kwargs)

    def test_wrong_directory(self):
        (self.root/'unrelated.py').write_text('print(42)')
        self.init()
        self.init()
        self.assertIn('api.cpp', self.call(CLI, 'clear', '--dry-run'))
        self.assertTrue((self.cpp/'api.cpp').exists())
        self.call(CLI, 'clear')
        self.assertFalse(self.cpp.exists())
        self.call(CLI, 'clear')
        self.assertEqual((self.root/'unrelated.py').read_text(), 'print(42)')

    def test_clear_edited(self):
        self.init()
        self.call(sys.executable, '-c', 'import cpp; assert cpp.lerp(2,6)==4')
        files = ['api.cpp', 'nested/new.cc', 'nested/example.hpp', 'tools/options.cmake',
                 'tools/cache/build/mine.cpp', 'notes.py', '.clangd', 'tools/runtime.py']
        for f in files:
            path = self.cpp/f
            path.parent.mkdir(exist_ok=True)
            path.write_text('mine')
        self.call(CLI, 'clear')
        for f in files:
            self.assertEqual((self.cpp/f).read_text(), 'mine')
        self.assertTrue((self.cpp/'api.hpp').exists())
        for f in ('__init__.py', '__init__.pyi', 'tools/pycpp.json', 'tools/CMakeLists.txt'):
            self.assertFalse((self.cpp/f).exists())
        self.assertFalse(list(self.cpp.glob('*.so')))

    def test_disabled_custom_name_and_readopt(self):
        (self.root/'cpp.py').write_text('x=1')
        self.init(fail=True)
        opt = ('--package', 'native_cpp')
        self.init(*opt)
        self.call(CLI, 'disable', *opt)
        self.call(CLI, 'clear', '--keep-sources', *opt)
        pkg = self.root/'native_cpp'
        self.assertEqual(sorted(p.name for p in pkg.iterdir()), ['api.cpp', 'api.hpp'])
        self.init(*opt, '--adopt')
        self.call(CLI, 'clear', *opt)
        self.assertEqual(sorted(p.name for p in pkg.iterdir()), ['api.cpp', 'api.hpp'])
        self.assertEqual((self.root/'cpp.py').read_text(), 'x=1')

    def test_rejects_unrelated_and_symlink(self):
        other = self.root/'other'
        (other/'tools').mkdir(parents=True)
        file = other/'tools/pycpp.json'
        file.write_text('{}')
        self.cpp.symlink_to(other, target_is_directory=True)
        self.call(CLI, 'clear', fail=True)
        self.cpp.unlink()
        other.rename(self.cpp)
        self.call(CLI, 'clear', fail=True)
        self.assertEqual((self.cpp/'tools/pycpp.json').read_text(), '{}')
        self.call(CLI, 'clear', '--package', '../other', fail=True)

    def test_lock_and_nested_link(self):
        self.init()
        external = self.root/'other'
        external.mkdir()
        (external/'build.ninja').write_text('keep')
        cache = self.cpp/'tools/cache'
        (cache/'build/link').symlink_to(external, target_is_directory=True)
        with (cache/'lock').open('r') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn('running', self.call(CLI, 'clear', fail=True))
        self.call(CLI, 'clear')
        self.assertEqual((external/'build.ninja').read_text(), 'keep')

    def test_force_tracked_source_warns(self):
        self.call('git', 'init', '-q')
        self.init()
        self.call('git', 'add', '-f', 'cpp/api.cpp')
        self.assertIn('private files', self.init())
        self.assertIn('private files', self.call(CLI, 'pack', '--python', sys.executable, fail=True))
        self.assertIn('cpp/api.cpp', self.call('git', 'ls-files'))

    def test_import_only_checkout(self):
        self.call('git', 'init', '-q')
        (self.root/'.gitignore').write_text('*.so\n')
        self.init()
        self.call(CLI, 'pack', '--python', sys.executable)
        self.call('git', 'add', 'cpp')
        self.call('git', '-c', 'user.name=Test', '-c', 'user.email=test@example.invalid',
                  '-c', 'commit.gpgsign=false', 'commit', '-qm', 'test')
        clone = self.root/'clone'
        self.call('git', 'clone', '-q', '--no-local', '.', clone)
        names = sorted(p.name for p in (clone/'cpp').iterdir())
        self.assertEqual(names[:3], ['.gitignore', '__init__.py', '__init__.pyi'])
        self.assertEqual(len(names), 4)
        self.assertTrue(names[-1].endswith('-darwin.so'))
        self.call(sys.executable, '-S', '-c', 'import cpp; assert cpp.lerp(2, 6) == 4',
                  cwd=clone, env={'PATH': '/usr/bin:/bin', 'HOME': str(self.root)})
        self.call(CLI, 'clear', cwd=clone, fail=True)
        self.assertTrue((clone/'cpp'/names[-1]).exists())

    def test_new_source_and_invalid_cpp(self):
        self.init()
        src = self.cpp/'engine.cpp'
        src.write_text('double extra() { return 7; }\n')
        with (self.cpp/'api.hpp').open('a') as h:
            h.write('double extra();\n')
        self.call(sys.executable, '-c', 'import cpp; assert cpp.extra()==7')
        stub = self.cpp/'__init__.pyi'
        when = stub.stat().st_mtime_ns
        src.write_text('double extra() { return 9; }\n')
        self.call(sys.executable, '-c', 'import cpp; assert cpp.extra()==9')
        self.assertEqual(when, stub.stat().st_mtime_ns)
        src.write_text('double extra() { return unknown; }\n')
        self.call(sys.executable, '-c', 'import cpp', fail=True)
        self.call(CLI, 'clear')
        self.assertTrue(src.exists())


if __name__ == '__main__':
    unittest.main()
