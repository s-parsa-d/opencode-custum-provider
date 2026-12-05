#!/usr/bin/env python3
import argparse
from datetime import datetime
import json
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import time

PROJECT = Path(__file__).resolve().parent.parent
FILES = ('manager.py', 'app.js', 'index.html', 'style.css')


def desktop_quote(value):
    value = str(value).replace('%', '%%')
    for char in ('\\', '"', '`', '$'):
        value = value.replace(char, '\\' + char)
    return '"' + value + '"'


def write_executable(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding='utf-8')
    path.chmod(0o755)


def preserve_existing(path):
    if not path.exists() and not path.is_symlink():
        return
    if path.is_symlink() or not path.is_file():
        raise SystemExit(f'Refusing to overwrite a non-regular file: {path}')
    backup = path.with_name(path.name + '.backup-' + datetime.now().strftime('%Y%m%d-%H%M%S-%f'))
    shutil.copy2(path, backup)
    backup.chmod(0o600)
    print(f'Backup: {backup}')


def launch(launcher, state_home):
    state = state_home / 'opencode-provider-manager'
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    log = state / 'manager.log'
    fd = os.open(log, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(fd, 'ab') as output:
        child = subprocess.Popen([str(launcher)], stdin=subprocess.DEVNULL, stdout=output, stderr=output, start_new_session=True)
    for _ in range(30):
        check = subprocess.run([str(launcher), '--status'], capture_output=True, text=True, timeout=5)
        if check.returncode == 0:
            print('Running: ' + check.stdout.strip())
            return
        if child.poll() not in (None, 0):
            raise SystemExit(f'Launch failed. See {log}')
        time.sleep(0.1)
    raise SystemExit(f'Installed, but startup could not be confirmed. See {log}')


def main():
    parser = argparse.ArgumentParser(description='Install OpenCode Providers for the current Linux user')
    parser.add_argument('--no-start', action='store_true', help='Install without opening the app')
    args = parser.parse_args()
    if not sys.platform.startswith('linux'):
        parser.error('This installer currently supports Linux only.')
    if os.geteuid() == 0:
        parser.error('Run this installer as your normal user, without sudo.')
    data_home = Path(os.environ.get('XDG_DATA_HOME', Path.home() / '.local/share'))
    state_home = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state'))
    target = data_home / 'opencode-provider-manager'
    launcher = Path.home() / '.local/bin/opencode-providers'
    desktop = data_home / 'applications/opencode-providers.desktop'
    for name in FILES:
        if not (PROJECT / 'app' / name).is_file():
            raise SystemExit(f'Missing application file: {name}')
    if target.is_symlink():
        raise SystemExit(f'Refusing to install through a symbolic link: {target}')
    target.mkdir(parents=True, exist_ok=True)
    for path in [*(target / name for name in FILES), launcher, desktop]:
        preserve_existing(path)
    for name in FILES:
        shutil.copyfile(PROJECT / 'app' / name, target / name)
        (target / name).chmod(0o644)
    command = shlex.join([sys.executable, str(target / 'manager.py')])
    write_executable(launcher, '#!/bin/sh\nexec ' + command + ' "$@"\n')
    desktop.parent.mkdir(parents=True, exist_ok=True)
    desktop.write_text(
        '[Desktop Entry]\nVersion=1.0\nType=Application\n'
        'Name=OpenCode Providers\nName[fa]=مدیریت پروایدرهای OpenCode\n'
        'Comment=Manage custom API providers for OpenCode Desktop\n'
        f'Exec={desktop_quote(launcher)}\n'
        'Icon=preferences-system\nTerminal=false\nCategories=Development;\nStartupNotify=false\n', encoding='utf-8')
    (target / 'installation.json').write_text(json.dumps({'version': '1.0.0', 'source': str(PROJECT)}, indent=2) + '\n')
    refresh = shutil.which('update-desktop-database')
    if refresh:
        subprocess.run([refresh, str(desktop.parent)], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    print(f'Installed: {target}\nLauncher: {launcher}\nApplication menu: OpenCode Providers')
    if str(launcher.parent) not in os.environ.get('PATH', '').split(os.pathsep):
        print('To use the command by name, add ~/.local/bin to your PATH, or use the full launcher path.')
    if not (Path('/opt/OpenCode/resources/opencode-cli').is_file() or shutil.which('opencode')):
        print('OpenCode was not found in the usual locations. Install OpenCode Desktop 2.x or set OPENCODE_PROVIDER_CLI.')
    if not args.no_start:
        launch(launcher, state_home)


if __name__ == '__main__':
    main()
