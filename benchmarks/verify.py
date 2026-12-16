"""Build clean copies, exercise both example packages and time the integer containers."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import sys
from tempfile import TemporaryDirectory

ROOT = Path(__file__).resolve().parents[1]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--cli', default=os.getenv('PYCPP_BIN', 'pycpp'))
    parser.add_argument('--std', choices=('17', '20'), default='20')
    parser.add_argument('--steps', type=int, default=200000)
    parser.add_argument('--size', type=int, default=100000)
    parser.add_argument('--rounds', type=int, default=15)
    parser.add_argument('--seed', type=int, default=2026)
    parser.add_argument('--strict', action='store_true', help='fail on a timing miss')
    parser.add_argument('--json', type=Path, help='write measurements and all paired samples')
    args = parser.parse_args()
    if not __debug__ or os.getenv('PYTHONOPTIMIZE'):
        parser.error('use a non-optimized Python process to keep all correctness checks enabled')
    cli = shutil.which(args.cli)
    if not cli:
        parser.error(f'cannot find {args.cli}')
    cli = os.path.abspath(cli)
    subprocess.run([cli, '--version'], check=True)
    with TemporaryDirectory(prefix='pycpp verify ') as tmp:
        folder = Path(tmp)
        (folder / '.idea').mkdir()
        for example in ('chain', 'containers'):
            case = folder / example
            (case / 'cpp').mkdir(parents=True)
            for src in ('api.cpp', 'api.hpp'):
                shutil.copyfile(ROOT/'examples'/example/'cpp'/src, case/'cpp'/src)
            env = dict(os.environ, PYTHONPATH=str(case), PYTHONNOUSERSITE='1')
            try:
                subprocess.run([cli, 'init', '--adopt', '--no-ide', '--python', sys.executable,
                                '--std', args.std], cwd=case, check=True)
                stub = (case/'cpp/__init__.pyi').read_text()
                for name in (('Chain',) if example == 'chain' else ('List', 'Dict')):
                    if f'class {name}:' not in stub:
                        raise RuntimeError(f'{name} not in generated stub')
                if example == 'chain':
                    shutil.copyfile(ROOT/'examples/chain/check.py', case/'check.py')
                    subprocess.run([sys.executable, '-X', 'dev', 'check.py'],
                                   cwd=case, env=env, check=True)
                    continue
                subprocess.run([sys.executable, '-X', 'dev', ROOT/'benchmarks/stability.py',
                                '--steps', str(args.steps), '--seed', str(args.seed)],
                               cwd=case, env=env, check=True)
                cmd = [sys.executable, ROOT/'benchmarks/containers.py', '--size', str(args.size),
                       '--rounds', str(args.rounds), '--seed', str(args.seed)]
                if args.json:
                    cmd.extend(['--json', args.json.resolve()])
                if args.strict:
                    cmd.append('--strict')
                return subprocess.run(cmd, cwd=case, env=env).returncode
            finally:
                if (case/'cpp/tools/pycpp.json').is_file():
                    subprocess.run([cli, 'clear', '--keep-sources'], cwd=case, check=True)


if __name__ == '__main__':
    sys.exit(main())
