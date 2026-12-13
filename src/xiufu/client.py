"""连引擎服务的客户端（命令行、MCP 共用）。引擎没开就自动在后台开一个；版本对不上且没有任务在跑就自动重启它。"""
import json, os, signal, subprocess, sys, time

import httpx

from . import __version__

STATE_DIR = os.path.expanduser('~/Library/Application Support/视频修复工具')
STATE_FILE = os.path.join(STATE_DIR, 'engine.json')


class EngineError(Exception): pass


def _state():
    try:
        with open(STATE_FILE) as f: return json.load(f)
    except (OSError, ValueError):
        return None


def _headers(st):
    t = (st or {}).get('token')
    return {'X-Xiufu-Token': t} if t else {}


def _alive(st):
    try:
        r = httpx.get(f'http://127.0.0.1:{st["port"]}/health', headers=_headers(st), timeout=2)
        return r.json() if r.status_code == 200 else None
    except Exception:
        return None


def start_engine():
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    try: os.chmod(STATE_DIR, 0o700)
    except OSError: pass
    log_path = os.path.join(STATE_DIR, 'engine.log')
    fd = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try: os.chmod(log_path, 0o600)
    except OSError: pass
    with os.fdopen(fd, 'a') as log:
        subprocess.Popen([sys.executable, '-m', 'xiufu.server'], stdout=log, stderr=log, stdin=subprocess.DEVNULL,
                         start_new_session=True)
    for _ in range(150):
        time.sleep(0.1)
        st = _state()
        if st and st.get('token') and _alive(st): return st
    raise EngineError(f'引擎没起来，看日志 {log_path}')


def _running(pid):
    try:
        os.kill(pid, 0); return True
    except ProcessLookupError:
        return False


def stop_engine():
    """停引擎，等进程真正退出（工程锁随进程释放）；5 秒还没退就强制结束。"""
    st = _state()
    if not st: return False
    try:
        os.kill(st['pid'], signal.SIGTERM)
    except ProcessLookupError:
        pass
    for _ in range(50):
        time.sleep(0.1)
        if not _running(st['pid']): break
    else:
        try: os.kill(st['pid'], signal.SIGKILL)
        except ProcessLookupError: pass
        time.sleep(0.2)
    try: os.remove(STATE_FILE)
    except OSError: pass
    return True


class Client:
    def __init__(self, source='Peter', autostart=True):
        self.source = source
        self.autostart = autostart
        self.http = None
        self._connect()

    def _connect(self):
        st = _state(); h = st and _alive(st)
        if h and (h['version'] != __version__ or not st.get('token')):
            if h['jobs_running']:
                raise EngineError(f'引擎版本 {h["version"]} 和这边 {__version__} 不同，但它还有任务在跑，等跑完再重启')
            stop_engine(); h = None
        if not h:
            if not self.autostart: raise EngineError('引擎没开')
            st = start_engine()
        self.base = f'http://127.0.0.1:{st["port"]}'
        if self.http is not None:
            try: self.http.close()
            except Exception: pass
        self.http = httpx.Client(base_url=self.base, headers=_headers(st), timeout=httpx.Timeout(60, read=1900))

    def _r(self, resp):
        if resp.status_code >= 400:
            try: msg = resp.json().get('detail', resp.text)
            except ValueError: msg = resp.text
            raise EngineError(msg)
        return resp.json() if resp.headers.get('content-type', '').startswith('application/json') else resp.content

    def _request(self, method, url, **kw):
        try:
            resp = self.http.request(method, url, **kw)
            if resp.status_code == 403:
                self._connect()
                resp = self.http.request(method, url, **kw)
        except httpx.TransportError:
            self._connect()
            resp = self.http.request(method, url, **kw)
        return self._r(resp)

    def get(self, url, **params):      # 参数名不能叫 path：/project/get 自己有 path 参数
        return self._request('GET', url, params={k: v for k, v in params.items() if v not in (None, '')})

    def post(self, url, body):
        return self._request('POST', url, json=body)

    # 常用的几个
    def cmd(self, dir, cmd, args=None, base_rev=None):
        return self.post('/cmd', {'dir': dir, 'cmd': cmd, 'args': args or {}, 'source': self.source, 'base_rev': base_rev})

    def job(self, dir, type, args=None):
        return self.post('/job', {'dir': dir, 'type': type, 'args': args or {}, 'source': self.source})

    def wait(self, jid, timeout=600):
        return self.get(f'/job/{jid}/wait', timeout=timeout)
