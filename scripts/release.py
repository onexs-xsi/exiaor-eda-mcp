"""Build a single version under dist/<version>, or list releases in numeric order."""
import argparse
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]


def run(*args, cwd=ROOT):
    subprocess.run(args, check=True, cwd=cwd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('build', 'list'))
    args = parser.parse_args()
    folder = ROOT / 'dist'
    if args.action == 'list':
        versions = [p for p in folder.glob('*') if p.is_dir() and re.fullmatch(r'\d+\.\d+\.\d+', p.name)]
        for path in sorted(versions, key=lambda p: tuple(map(int, p.name.split('.'))), reverse=True):
            print(path.name, 'desktop' if (path / 'OToolEDA/desktop-release.json').exists() else 'partial')
        return
    version = tomllib.loads((ROOT / 'pyproject.toml').read_text('utf-8'))['project']['version']
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        parser.error('Expected a numeric release version')
    output = folder / version
    if (output / 'OToolEDA').exists():
        parser.error('This desktop version already exists. Build in a clean checkout or increment the version.')
    ext = ROOT / 'extension'
    if json.loads((ext / 'extension.json').read_text('utf-8'))['version'] != version:
        parser.error('Synchronize the plugin and Python versions first')
    npm = shutil.which('npm.cmd' if os.name == 'nt' else 'npm')
    if not npm:
        parser.error('npm is required')
    run(npm, 'ci', '--no-audit', '--no-fund', cwd=ext)
    run(npm, 'run', 'typecheck', cwd=ext)
    run(sys.executable, '-m', 'exiaor_eda_mcp', 'build-extension')
    for test in sorted(ext.glob('test-*.mjs')):
        run('node', test.name, cwd=ext)
    run(sys.executable, 'scripts/build_desktop.py')
    print(output)


if __name__ == '__main__':
    main()
