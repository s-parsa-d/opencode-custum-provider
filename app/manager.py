#!/usr/bin/env python3
import argparse
import copy
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import Request, build_opener, HTTPRedirectHandler

VERSION = '1.0.0'
ROOT = Path(__file__).resolve().parent
CONFIG_HOME = Path(os.environ.get('XDG_CONFIG_HOME', Path.home() / '.config'))
STATE_HOME = Path(os.environ.get('XDG_STATE_HOME', Path.home() / '.local/state'))
CONFIG = Path(os.environ.get('OPENCODE_PROVIDER_CONFIG', CONFIG_HOME / 'opencode/opencode.json')).expanduser().resolve()
STATE = STATE_HOME / 'opencode-provider-manager'


def find_cli():
    override = os.environ.get('OPENCODE_PROVIDER_CLI')
    if override:
        return shutil.which(override) or str(Path(override).expanduser())
    packaged = Path('/opt/OpenCode/resources/opencode-cli')
    if packaged.is_file() and os.access(packaged, os.X_OK):
        return str(packaged)
    installed = [p for p in (CONFIG_HOME / 'ai.opencode.desktop/cli').glob('*/opencode-cli') if os.access(p, os.X_OK)]
    if installed:
        return str(max(installed, key=lambda path: path.stat().st_mtime))
    return shutil.which('opencode') or str(Path.home() / '.opencode/bin/opencode')


CLI = find_cli()
PROTOCOLS = {
    'chat': '@opencode/ai/providers/openai-compatible',
    'responses': '@opencode/ai/providers/openai-compatible/responses',
    'anthropic': '@opencode/ai/providers/anthropic-compatible',
}
LOCK = threading.Lock()
TOKEN = secrets.token_urlsafe(32)


def load_config():
    raw = CONFIG.read_bytes() if CONFIG.exists() else b'{}'
    try:
        doc = json.loads(raw)
    except ValueError:
        raise ValueError('فایل تنظیمات JSON معتبر نیست؛ برای حفظ تنظیمات هیچ تغییری اعمال نشد.')
    if not isinstance(doc, dict):
        raise ValueError('ساختار تنظیمات باید یک شیء JSON باشد.')
    if 'provider' in doc:
        raise ValueError('این فایل از قالب قدیمی provider استفاده می‌کند؛ این نسخه برای قالب providers در OpenCode Desktop 2.x ساخته شده است.')
    for key in ('providers',):
        if key in doc and not isinstance(doc[key], dict):
            raise ValueError('بخش providers در فایل تنظیمات معتبر نیست.')
    for provider in doc.get('providers', {}).values():
        if not isinstance(provider, dict) or any(not isinstance(provider.get(key, {}), dict) for key in ('settings', 'models')):
            raise ValueError('ساختار یکی از پروایدرهای ذخیره‌شده معتبر نیست.')
    return doc, raw, hashlib.sha256(raw).hexdigest()


def write_config(doc, raw):
    CONFIG.parent.mkdir(parents=True, exist_ok=True)
    if CONFIG.exists():
        backup = CONFIG.with_name(f'opencode.json.provider-backup-{time.time_ns()}')
        fd = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, 'wb') as f:
            f.write(raw)
    fd, tmp = tempfile.mkstemp(dir=CONFIG.parent, prefix='.provider-')
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(doc, f, ensure_ascii=False, indent=2)
            f.write('\n')
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, CONFIG)
    finally:
        if os.path.exists(tmp):
            os.unlink(tmp)


def reload_config():
    try:
        result = subprocess.run([str(CLI), 'reload'], capture_output=True, timeout=55)
        return result.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        return False


def public_state():
    doc, _, revision = load_config()
    providers = []
    for key, p in doc.get('providers', {}).items():
        settings = p.get('settings', {})
        protocol = next((k for k, v in PROTOCOLS.items() if v == p.get('package')), None)
        providers.append({
            'id': key, 'name': p.get('name', key), 'url': settings.get('baseURL', ''),
            'protocol': protocol, 'hasKey': bool(settings.get('apiKey')),
            'models': list(p.get('models', {})),
        })
    return {'providers': providers, 'revision': revision, 'config': str(CONFIG), 'default': doc.get('model')}


def validate_url(value):
    if not isinstance(value, str):
        raise ValueError('آدرس سرویس معتبر نیست.')
    value = value.strip().rstrip('/')
    url = urlsplit(value)
    if url.scheme not in ('http', 'https') or not url.hostname or url.username or url.password or url.query or url.fragment:
        raise ValueError('Base URL باید یک آدرس http یا https بدون نام کاربری، query یا fragment باشد.')
    return value


def save_provider(data):
    pid = data.get('id', '').strip()
    if not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_.-]{0,79}', pid):
        raise ValueError('شناسه باید با حرف یا عدد شروع شود و فقط شامل حروف انگلیسی، عدد، نقطه، خط تیره یا زیرخط باشد.')
    protocol = data.get('protocol')
    if protocol not in PROTOCOLS:
        raise ValueError('نوع API را انتخاب کنید.')
    url = validate_url(data.get('url', ''))
    models = list(dict.fromkeys(x.strip() for x in data.get('models', []) if isinstance(x, str) and x.strip()))
    if not models or len(models) > 200 or any(len(x) > 200 or '#' in x or '\n' in x for x in models):
        raise ValueError('حداقل یک شناسهٔ مدل معتبر وارد کنید (حداکثر ۲۰۰ مدل).')
    name = data.get('name', '').strip() or pid
    if len(name) > 160:
        raise ValueError('نام پروایدر بیش از حد طولانی است.')
    with LOCK:
        doc, raw, revision = load_config()
        if data.get('revision') != revision:
            raise ValueError('تنظیمات تغییر کرده است. فهرست را تازه کنید و دوباره ذخیره کنید.')
        providers = doc.setdefault('providers', {})
        if pid in providers and not data.get('editing'):
            raise ValueError('این شناسه قبلاً وجود دارد؛ از دکمهٔ ویرایش استفاده کنید.')
        p = copy.deepcopy(providers.get(pid, {}))
        p.update(name=name, package=PROTOCOLS[protocol])
        settings = p.setdefault('settings', {})
        settings.update(baseURL=url, transport='http')
        key = data.get('key', '')
        if not isinstance(key, str) or '\r' in key or '\n' in key or len(key) > 16000:
            raise ValueError('کلید API معتبر نیست.')
        if key.strip():
            settings['apiKey'] = key.strip()
        elif data.get('clearKey'):
            settings.pop('apiKey', None)
        old_models = p.get('models', {})
        p['models'] = {m: copy.deepcopy(old_models.get(m, {'name': m, 'capabilities': {'tools': True}})) for m in models}
        providers[pid] = p
        default = doc.get('model')
        if data.get('default'):
            doc['model'] = {'providerID': pid, 'model': models[0]}
        elif isinstance(default, dict) and default.get('providerID') == pid and default.get('model') not in models:
            raise ValueError('مدل پیش‌فرض را حذف کرده‌اید؛ گزینهٔ انتخاب مدل اول به‌عنوان پیش‌فرض را فعال کنید.')
        write_config(doc, raw)
    return {'saved': True, 'reloaded': reload_config(), **public_state()}


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def fetch_models(data):
    url = validate_url(data.get('url', ''))
    key = data.get('key', '').strip()
    if not key and data.get('id') and not data.get('clearKey'):
        doc, _, _ = load_config()
        saved = doc.get('providers', {}).get(data['id'], {}).get('settings', {})
        if saved.get('baseURL', '').rstrip('/') == url:
            key = saved.get('apiKey', '')
    if not isinstance(key, str) or '\r' in key or '\n' in key:
        raise ValueError('کلید API معتبر نیست.')
    headers = {'Accept': 'application/json'}
    if key:
        if data.get('protocol') == 'anthropic':
            headers.update({'x-api-key': key, 'anthropic-version': '2023-06-01'})
        else:
            headers['Authorization'] = 'Bearer ' + key
    try:
        with build_opener(NoRedirect()).open(Request(url + '/models', headers=headers), timeout=12) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError('پاسخ فهرست مدل‌ها بیش از حد بزرگ است.')
            result = json.loads(raw)
        models = sorted({x['id'] for x in result.get('data', []) if isinstance(x, dict) and isinstance(x.get('id'), str)})
        if not models:
            raise ValueError('سرویس مدل قابل‌استفاده‌ای برنگرداند؛ شناسهٔ مدل‌ها را دستی وارد کنید.')
        return {'models': models, 'message': f'{len(models)} مدل دریافت شد.'}
    except HTTPError as e:
        raise ValueError(f'سرویس خطای HTTP {e.code} برگرداند. آدرس و کلید را بررسی کنید.')
    except (URLError, TimeoutError, OSError):
        raise ValueError('اتصال به سرویس برقرار نشد؛ آدرس، شبکه و کلید را بررسی کنید.')
    except (json.JSONDecodeError, AttributeError, TypeError):
        raise ValueError('پاسخ سرویس فهرست مدل معتبر نیست؛ مدل‌ها را دستی وارد کنید.')


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def reply(self, status, body, kind='application/json; charset=utf-8'):
        raw = body.encode() if isinstance(body, str) else json.dumps(body, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', kind)
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; script-src 'self'; style-src 'self'; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        self.send_header('Content-Length', str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def allowed(self):
        return self.headers.get('Host') == f'127.0.0.1:{self.server.server_port}'

    def do_GET(self):
        if not self.allowed():
            return self.reply(403, {'error': 'Invalid host'})
        if self.path == '/':
            return self.reply(200, (ROOT / 'index.html').read_text().replace('__TOKEN__', TOKEN), 'text/html; charset=utf-8')
        if self.path == '/app.js':
            return self.reply(200, (ROOT / 'app.js').read_text(), 'text/javascript; charset=utf-8')
        if self.path == '/style.css':
            return self.reply(200, (ROOT / 'style.css').read_text(), 'text/css; charset=utf-8')
        if self.path == '/api/health' and secrets.compare_digest(self.headers.get('X-Manager-Token', ''), TOKEN):
            return self.reply(200, {'version': VERSION})
        if self.path == '/api/providers' and secrets.compare_digest(self.headers.get('X-Manager-Token', ''), TOKEN):
            try:
                return self.reply(200, public_state())
            except ValueError as e:
                return self.reply(400, {'error': str(e)})
        self.reply(404, {'error': 'Not found'})

    def do_POST(self):
        origin = f'http://127.0.0.1:{self.server.server_port}'
        if not self.allowed() or self.headers.get('Origin', origin) != origin or not secrets.compare_digest(self.headers.get('X-Manager-Token', ''), TOKEN):
            return self.reply(403, {'error': 'Unauthorized request'})
        try:
            size = int(self.headers.get('Content-Length', '0'))
            if size < 1 or size > 100000:
                raise ValueError('درخواست نامعتبر است.')
            data = json.loads(self.rfile.read(size))
            if not isinstance(data, dict):
                raise ValueError('درخواست نامعتبر است.')
            if self.path == '/api/save':
                result = save_provider(data)
            elif self.path == '/api/models':
                result = fetch_models(data)
            else:
                return self.reply(404, {'error': 'Not found'})
            self.reply(200, result)
        except (ValueError, TypeError, AttributeError) as e:
            self.reply(400, {'error': str(e)})
        except Exception:
            self.reply(500, {'error': 'عملیات انجام نشد. مجوز دسترسی به فایل تنظیمات را بررسی کنید.'})


def open_browser(url):
    try:
        subprocess.Popen(['xdg-open', url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        print(f'Open this address in your browser: {url}', file=sys.stderr)


def instance_info():
    try:
        data = json.loads((STATE / 'instance.json').read_text())
        url = urlsplit(data['url'])
        if url.scheme != 'http' or url.hostname != '127.0.0.1' or not url.port:
            return None
        request = Request(data['url'] + 'api/health', headers={'X-Manager-Token': data['token']})
        with build_opener(NoRedirect()).open(request, timeout=2) as response:
            response.read(1)
        return data
    except (OSError, ValueError, KeyError, TypeError):
        return None


def handle_shutdown(*_):
    raise KeyboardInterrupt


def main():
    parser = argparse.ArgumentParser(description='Local custom provider manager for OpenCode Desktop 2.x')
    parser.add_argument('--version', action='version', version=VERSION)
    parser.add_argument('--no-open', action='store_true', help='Do not open the browser')
    parser.add_argument('--status', action='store_true', help='Print the running manager URL')
    parser.add_argument('--stop', action='store_true', help='Stop the running manager')
    args = parser.parse_args()
    if args.status or args.stop:
        info = instance_info()
        if not info:
            print('OpenCode Providers is not running.')
            return 1 if args.status else 0
        if args.stop:
            os.kill(int(info['pid']), signal.SIGTERM)
            print('OpenCode Providers stopped.')
        else:
            print(info['url'])
        return 0
    STATE.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (STATE / 'instance.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            for _ in range(20):
                info = instance_info()
                if info:
                    if not args.no_open:
                        open_browser(info['url'])
                    print(info['url'], flush=True)
                    return 0
                time.sleep(0.1)
            print('Another manager instance is starting. Try again shortly.', file=sys.stderr)
            return 1
        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        url = f'http://127.0.0.1:{server.server_port}/'
        fd, tmp = tempfile.mkstemp(dir=STATE, prefix='.instance-')
        with os.fdopen(fd, 'w') as f:
            json.dump({'url': url, 'pid': os.getpid(), 'token': TOKEN}, f)
        os.replace(tmp, STATE / 'instance.json')
        print(url, flush=True)
        if not args.no_open:
            open_browser(url)
        signal.signal(signal.SIGTERM, handle_shutdown)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
            (STATE / 'instance.json').unlink(missing_ok=True)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
