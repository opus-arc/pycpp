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

    def test_two_packages_move_and_share(self):
        self.call('git', 'init', '-q')
        (self.root/'.idea').mkdir()
        self.init('left', '--package', 'cpp')
        self.init('right/cpp')
        left = self.root/'left/cpp'
        right = self.root/'right/cpp'
        (left/'api.hpp').write_text('double twice(double n);\n')
        (left/'api.cpp').write_text('double twice(double n) {return 2*n;}\n')
        (left/'tones.cpp').write_text('double other() {return 1;}\n')
        (left/'tools/options.cmake').write_text('# local settings\n')
        other = (right/'api.cpp').stat()
        def run_pair(base, cwd):
            first = f'from {base} import cpp as a'
            second = 'from right import cpp as b'
            check = ('assert a.twice(4)==8 and b.lerp(2,6)==4; '
                     'assert not hasattr(a,"lerp") and not hasattr(b,"twice")')
            for x, y in ((first, second), (second, first)):
                self.call(sys.executable, '-BS', '-c', '; '.join((x, y, check)), cwd=cwd)
        run_pair('left', self.root)
        self.call(sys.executable, '-B', '-c', 'import cpp; assert cpp.twice(4)==8', cwd=left.parent)
        listing = self.call(CLI, 'ls')
        self.assertIn('left/cpp', listing)
        self.assertIn('right/cpp', listing)
        for args in [('clear',), ('move', 'audio'), ('pack',)]:
            self.assertIn('Multiple packages', self.call(CLI, *args, fail=True))
        self.call(CLI, 'move', 'left/cpp', 'audio/voices', '--dry-run')
        self.assertFalse((self.root/'audio').exists())
        self.call(CLI, 'move', 'left', 'audio/voices/cpp', '--no-ide')
        dest = self.root/'audio/voices/cpp'
        self.assertFalse(left.exists())
        self.assertIn('audio/voices/cpp', self.call(CLI, 'ls'))
        self.assertNotIn('left/cpp', self.call(CLI, 'ls'))
        self.assertIn(str(dest/'tones.cpp'), (dest/'tools/cache/build/compile_commands.json').read_text())
        self.assertEqual((right/'api.cpp').stat().st_mtime_ns, other.st_mtime_ns)
        run_pair('audio.voices', self.root)
        for package in ('audio/voices/cpp', 'right'):
            self.call(CLI, 'pack', package, '--python', sys.executable)
        self.call('git', 'add', '.')
        paths = self.call('git', 'ls-files').splitlines()
        self.assertEqual(len(paths), 8, paths)
        self.assertFalse(any(f.endswith(('.cpp','.hpp')) or '/tools/' in f for f in paths))
        clone = self.root/'delivery'
        self.call('git', 'checkout-index', '-a', f'--prefix={clone}/')
        run_pair('audio.voices', clone)
        self.call(CLI, 'clear', 'audio/voices')
        self.assertEqual((dest/'tools/options.cmake').read_text(), '# local settings\n')
        self.assertTrue((dest/'tones.cpp').exists())
        self.assertTrue((right/'tools/pycpp.json').exists())
        self.call(CLI, 'clear', 'right')

    def test_move_with_collisions_and_rollback(self):
        (self.root/'.idea').mkdir()
        self.init()
        (self.root/'occupied/cpp').mkdir(parents=True)
        user = self.root/'occupied/cpp/api.cpp'
        user.write_text('owned by user')
        other = self.root/'external'
        other.mkdir()
        (self.root/'link').symlink_to(other, target_is_directory=True)
        (other/'.git').mkdir()
        for target in ('occupied', 'cpp/deep', '../outside', 'link', 'external'):
            self.call(CLI, 'move', target, '--no-ide', fail=True)
        self.assertEqual(user.read_text(), 'owned by user')
        with (self.cpp/'tools/cache/lock').open('r') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertIn('running', self.call(CLI, 'move', 'other', '--no-ide', fail=True))
        self.call(CLI, 'move', 'fail', '--no-ide', '--python', '/usr/bin/false', fail=True)
        self.assertTrue((self.cpp/'api.cpp').is_file())
        self.assertFalse((self.root/'fail/cpp').exists())
        self.call(sys.executable, '-B', '-c', 'import cpp; assert cpp.lerp(2, 6)==4')
        self.call(CLI, 'move', 'my files/音色', '--no-ide')
        self.assertIn('my files/音色/cpp', self.call(CLI, 'ls'))
        self.call(CLI, 'move', '.', '--no-ide')
        self.call(CLI, 'clear')
        self.assertFalse(self.cpp.exists())

    def test_init_from_subfolder_and_named_package(self):
        (self.root/'.idea').mkdir()
        folder = self.root/'engine'
        folder.mkdir()
        self.init(cwd=folder)
        self.init('render', '--package', 'fx')
        self.call(CLI, 'sync', '.', cwd=folder)
        self.assertIn('render/fx', self.call(CLI, 'ls'))
        self.assertFalse(self.cpp.exists())
        self.call(CLI, 'disable', 'engine')
        self.assertIn('[disabled]', self.call(CLI, 'ls'))
        self.init('engine/cpp')
        self.call(CLI, 'clear', 'engine')
        self.call(CLI, 'move', 'render/fx', 'mix', '--no-ide')
        self.assertIn('mix/fx', self.call(CLI, 'ls'))
        self.call(CLI, 'clear', 'mix/fx')
        self.assertIn('No managed', self.call(CLI, 'ls'))


if __name__ == '__main__':
    unittest.main()
