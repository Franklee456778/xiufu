"""连引擎服务的客户端（命令行、MCP 共用）。引擎没开就自动在后台开一个；版本对不上且没有任务在跑就自动重启它。"""
import json, os, re, signal, subprocess, sys, time

import httpx

from . import API, CODE_HASH, __version__, _calc_code_hash, plat

STATE_DIR = plat.state_dir()
STATE_FILE = os.path.join(STATE_DIR, 'engine.json')


class EngineError(Exception): pass


def _state():
    try:
        with open(STATE_FILE, encoding='utf-8') as f: return json.load(f)
    except (OSError, ValueError):
        return None


def _headers(st, source=None):
    t = (st or {}).get('token')
    h = {'X-Xiufu-Token': t} if t else {}
    if source: h['X-Xiufu-Source'] = source
    return h


def _alive(st):
    try:
        r = httpx.get(f'http://127.0.0.1:{st["port"]}/health', headers=_headers(st), timeout=2, trust_env=False)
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
    # Windows：引擎（和它开的子进程）一律 UTF-8 模式——不然按系统编码（中文系统 GBK）读写中文 JSON、解 ffmpeg 输出会出错
    env = {**os.environ, 'PYTHONUTF8': '1'} if plat.IS_WIN else None
    with os.fdopen(fd, 'a', encoding='utf-8') as log:
        plat.detached_popen([sys.executable, '-m', 'xiufu.server'], stdout=log, stderr=log, stdin=subprocess.DEVNULL, env=env)
    for _ in range(600 if plat.IS_WIN else 150):     # Windows 第一次开时杀毒软件要扫一遍新文件，最多等 60 秒
        time.sleep(0.1)
        st = _state()
        if st and st.get('token') and _alive(st): return st
    raise EngineError(f'引擎没起来，看日志 {log_path}')


def _running(pid):
    if plat.IS_WIN: return plat.win_alive(pid)
    try:
        os.kill(pid, 0); return True
    except ProcessLookupError:
        return False


_SERVER_ARGS = re.compile(r'(?:^|\s)-m\s+xiufu\.server(?:\s|$)|(?:^|[\s/\\])xiufu(?:\.exe)?\s+serve(?:\s|$)')


def is_server_process(exe, cmd):
    """是不是引擎进程：程序本身得是 Python 或 xiufu，参数是 -m xiufu.server / xiufu serve。
    以前只看命令行里有没有这几个字，终端里正好提到它的命令（pgrep、grep、脚本）也会被当成引擎关掉（12-15 实测）。"""
    name = os.path.basename((exe or '').replace('\\', '/')).lower()
    if not (name.startswith('python') or name.startswith('xiufu')): return False
    if 'xiufu mcp' in cmd: return False
    return bool(_SERVER_ARGS.search(cmd))


def cleanup_orphan_servers(keep_pids=()):
    """清理本机所有旧的 / 脱管的 xiufu 后台引擎进程（释放它们占用的工程 .lock），不碰 xiufu mcp。"""
    keep = {os.getpid(), os.getppid(), *(int(p) for p in keep_pids if p)}
    pids = set()
    st = _state()
    if st and st.get('pid') and int(st['pid']) not in keep:
        pids.add(int(st['pid']))
    try:
        if plat.IS_WIN:
            procs = plat.win_processes(with_exe=True)
        else:
            def ps(field):
                out = subprocess.run(['ps', '-axo', f'pid=,{field}='], capture_output=True, text=True, timeout=3).stdout
                d = {}
                for line in out.splitlines():
                    parts = line.strip().split(None, 1)
                    if len(parts) == 2 and parts[0].isdigit(): d[int(parts[0])] = parts[1]
                return d
            exes, cmds = ps('comm'), ps('command')      # comm = 程序文件的完整路径（路径里有空格也不拆开）
            procs = [(pid, exes.get(pid, ''), cmd) for pid, cmd in cmds.items()]
        for pid, exe, cmd in procs:
            if pid in keep: continue
            if is_server_process(exe, cmd):
                pids.add(pid)
    except Exception:
        pass
    for pid in pids:
        if plat.IS_WIN: plat.win_end(pid); continue
        try: os.kill(pid, signal.SIGTERM)
        except OSError: pass
    deadline = time.time() + 4.5
    alive = {p for p in pids if _running(p)}
    while alive and time.time() < deadline:
        time.sleep(0.1)
        alive = {p for p in alive if _running(p)}
    for pid in alive:
        if plat.IS_WIN: plat.win_end(pid, force=True); continue
        try: os.kill(pid, signal.SIGKILL)
        except OSError: pass
    if alive:
        time.sleep(0.2)
    return sorted(pids)


def stop_engine():
    """停掉全部后台引擎进程（含脱管孤儿进程），等进程真正退出以释放工程 .lock。"""
    killed = cleanup_orphan_servers()
    try: os.remove(STATE_FILE)
    except OSError: pass
    return bool(killed)


class Client:
    def __init__(self, source='Peter', autostart=True):
        self.source = source
        self.autostart = autostart
        self.http = None
        self._connect()

    def _connect(self):
        st = _state(); h = st and _alive(st)
        if h and st.get('token') and h.get('code_hash') and h.get('code_hash') == _calc_code_hash():
            # 引擎跑的就是硬盘上现在的代码：不管这个进程自己是不是旧的，都不许杀它。
            # 以前拿进程启动时记下的 CODE_HASH / 版本号比：改过代码后，开着没重启的 MCP 进程（Claude 桌面版等）每连一次就把新引擎杀掉重启，
            # 和 App 来回抢（v0.7.4 实测：画面核对帧号时引擎正好不在 → 显示「没有代理」）
            if h.get('api') != API:
                raise EngineError(f'这个 MCP 进程是旧代码（接口 {API}），引擎已是新版（接口 {h.get("api")}）：重开 Claude 或重连 xiufu 连接器')
        elif h and (h['version'] != __version__ or h.get('api') != API or h.get('code_hash') != CODE_HASH or not st.get('token')):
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
        # trust_env=False：不走系统 / 环境变量里的代理（HTTP_PROXY 等）。httpx 默认会走：设了代理又没设 NO_PROXY 的电脑上，
        # 连本机引擎的请求（带口令、工程路径）会先发到代理服务器（12-15 实测）
        self.http = httpx.Client(base_url=self.base, headers=_headers(st, self.source), timeout=httpx.Timeout(60, read=1900),
                                 trust_env=False)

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
