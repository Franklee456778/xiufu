"""安全加固回归测试：鉴权与跨站拦截、打开工程静态解析试验工序、路径穿越拦截、Lua 注入与 FFmpeg 滤镜元数据过滤。"""
import json, os, subprocess

import cv2, numpy as np, pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from xiufu import compose, frames, keying, ops, reference, review, sam, server
from xiufu.project import Project, ProjectError


def _video(path, n=6, size='160x90'):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=size={size}:rate=24',
                    '-frames:v', str(n), '-c:v', 'libx264', '-pix_fmt', 'yuv420p', path], check=True)
    return path


@pytest.fixture
def proj(tmp_path):
    d = tmp_path / '第15镜'; d.mkdir()
    orig = _video(str(d / 'ZB_20260102_15镜.mp4'))
    P = Project.create(str(d / '修复工程'), orig)
    yield P, tmp_path
    P.close()


def test_local_only_and_token_auth(monkeypatch):
    monkeypatch.setattr(server, 'E', server.Engine())
    monkeypatch.setattr(server, 'SERVER_TOKEN', 'sec_tok_123')
    # 真引擎（有口令时）不认 TestClient 默认的 Host: testserver，只认 127.0.0.1 / localhost（12-15）
    assert TestClient(server.app).get('/health', headers={'X-Xiufu-Token': 'sec_tok_123'}).status_code == 403
    c = TestClient(server.app, base_url='http://127.0.0.1:47821')

    assert c.get('/health').status_code == 403
    assert c.get('/health', headers={'X-Xiufu-Token': 'wrong'}).status_code == 403
    assert c.get('/health', headers={'X-Xiufu-Token': 'sec_tok_123'}).status_code == 200

    # Origin userinfo@ 绕过、Origin: null、跨站 Sec-Fetch-Site 与 DNS 重绑定均应拒绝
    h_ok = {'X-Xiufu-Token': 'sec_tok_123'}
    assert c.get('/health', headers={**h_ok, 'Origin': 'http://localhost:80@evil.com'}).status_code == 403
    assert c.get('/health', headers={**h_ok, 'Origin': 'null'}).status_code == 403
    assert c.get('/health', headers={**h_ok, 'Sec-Fetch-Site': 'cross-site'}).status_code == 403
    assert c.get('/health', headers={**h_ok, 'Host': 'evil.com:47821'}).status_code == 403
    assert c.get('/health', headers={**h_ok, 'Origin': 'http://127.0.0.1:47821'}).status_code == 200

    ws = 'ws://127.0.0.1:47821/events'      # TestClient 的 WebSocket 不跟 base_url，要写全地址才不是 Host: testserver
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect(ws):
            pass
    with c.websocket_connect(ws, headers=h_ok):
        pass


def test_static_ast_inspect_without_exec(proj):
    P, tmp_path = proj
    canary = tmp_path / 'PWNED'
    os.makedirs(P.path('工序'), exist_ok=True)
    with open(P.path('工序/危险试验.py'), 'w', encoding='utf-8') as f:
        f.write(
            f'open({str(canary)!r}, "w").write("boom")\n'
            'from xiufu.ops import Op\n'
            'class 工序(Op):\n'
            '    阶段 = "增量"\n'
            '    说明 = "静态解析不执行顶层代码"\n'
            '    参数说明 = {"阈值": (0.5, "测试参数")}\n'
        )
    kinds = ops.describe(P.dir)
    item = next(k for k in kinds if k['种类'] == '工程:危险试验')
    assert item['阶段'] == '增量' and item['参数']['阈值']['默认'] == 0.5
    assert not canary.exists()

    # 工程状态 / problems 检查试验工序阶段时同样不执行顶层代码
    P.data['工序'] = [{'编号': 1, '种类': '工程:危险试验', '参数': {}, '名字': '危险试验', '停用': False}]
    pr = P.problems()
    assert any('YUV 增量出片' in s for s in pr)
    assert not canary.exists()


def test_path_traversal_guards(proj):
    P, tmp_path = proj
    orig = P.data['原片']['文件']

    # 1. 镜号穿越
    with pytest.raises(ProjectError):
        Project.create(str(tmp_path / '恶意工程'), orig, shot='../evil')
    with pytest.raises(ProjectError):
        P.apply('param_set', {'path': '镜号', 'value': '../../evil'})

    # 2. 素材名穿越（登记、SAM、参考片、抠像）
    m = np.zeros((6, 1, 90, 160), np.uint8)
    mf = str(tmp_path / 'm.npy'); np.save(mf, m)
    for bad in ('../evil', 'a/b', 'a\\b', '..'):
        with pytest.raises(ProjectError):
            P.apply('asset_add', {'name': bad, 'file': mf, 'crop': [0, 0, 160, 90], 'objects': ['x']})
        with pytest.raises(ProjectError):
            reference.job_args(P, bad, {'种类': '参考片', '文件': orig}, 'j1')

    # 3. 试验工序路径穿越与软链逃逸
    outside_py = tmp_path / 'outside.py'
    outside_py.write_text('from xiufu.ops import Op\nclass 工序(Op): pass\n', encoding='utf-8')
    with pytest.raises(ops.OpError):
        ops.code_file('工程:../../outside', P.dir)
    os.makedirs(P.path('工序'), exist_ok=True)
    os.symlink(str(outside_py), P.path('工序/软链.py'))
    with pytest.raises(ops.OpError):
        ops.code_file('工程:软链', P.dir)

    # 4. frame_png(layer='qc' / 'evidence') 与 review.get 路径穿越
    secret_png = tmp_path / 'secret.png'
    cv2.imwrite(str(secret_png), np.zeros((16, 16, 3), np.uint8))
    os.makedirs(P.path('审片/20261213_01'), exist_ok=True)
    ok_png = P.path('审片/20261213_01/接触表.png')
    cv2.imwrite(ok_png, np.zeros((16, 16, 3), np.uint8))

    assert frames.frame_png(P, 'qc', 0, name='20261213_01/接触表').startswith(b'\x89PNG')
    with pytest.raises(ValueError):
        frames.frame_png(P, 'qc', 0, name=str(secret_png))
    with pytest.raises(ValueError):
        frames.frame_png(P, 'qc', 0, name='../../secret')
    with pytest.raises(ValueError):
        frames.frame_png(P, 'evidence', 0, op=1, name='../../secret')
    with pytest.raises(ValueError):
        review.get(P.dir, '../../第15镜')


def test_keying_lua_and_param_sanitization(proj, monkeypatch):
    P, _ = proj
    s = keying._lua_str('/tmp/a"b\nc\\d\x00.mp4')
    assert '\n' not in s and '\x00' not in s and s == r'"/tmp/a\"b\nc\\d.mp4"'

    monkeypatch.setattr(keying, 'status', lambda: {'可用': True, 'Fusion': '/mock', 'fuscript': '/mock/fuscript', '问题': None})
    monkeypatch.setattr(keying.plat, 'IS_WIN', False)      # 查的是参数过滤；Windows 版本来就拦住整个抠像（test_windows.py）
    with pytest.raises(ValueError):
        keying.job_args(P, '正常抠像', {'高阈': '0.5; os.execute("id")'}, 'j1')
    with pytest.raises(ValueError):
        keying.job_args(P, '正常抠像', {'预模糊': '1; os.execute("id")'}, 'j1')
    with pytest.raises(ValueError):
        keying.job_args(P, '正常抠像', {'幕色': ['0;os.execute("id")', 1, 0]}, 'j1')
    with pytest.raises(ProjectError):
        keying.job_args(P, '../逃逸', {}, 'j1')


def test_ffmpeg_color_metadata_filter_injection(monkeypatch):
    compose.color_of.cache_clear()
    fake = json.dumps({'streams': [{
        'color_space': 'smpte170m',
        'color_primaries': 'bt709,movie=/etc/passwd',
        'color_transfer': 'bt709;nullsink',
    }]})
    monkeypatch.setattr(subprocess, 'run', lambda *a, **k: type('R', (), {'stdout': fake})())
    c = compose.color_of('/fake/video.mp4')
    assert c['setparams'] == 'color_primaries=bt709:color_trc=bt709:colorspace=smpte170m'
    compose.color_of.cache_clear()


def test_client_auto_reloads_rotated_token(monkeypatch):
    import httpx
    from xiufu import API, CODE_HASH, __version__, client
    state = {'port': 47821, 'token': 'tok_old'}
    monkeypatch.setattr(client, '_state', lambda: dict(state))
    monkeypatch.setattr(client, '_alive', lambda st: {'version': __version__, 'api': API, 'code_hash': CODE_HASH, 'jobs_running': []} if st.get('token') == state['token'] else None)

    def handler(request: httpx.Request):
        if request.headers.get('X-Xiufu-Token') != state['token']:
            return httpx.Response(403, text='forbidden')
        return httpx.Response(200, json={'ok': True, 'tok': state['token']})

    orig_http_client = httpx.Client
    monkeypatch.setattr(httpx, 'Client', lambda **kw: orig_http_client(transport=httpx.MockTransport(handler), **kw))
    cl = client.Client('Claude', autostart=False)
    assert cl.get('/health')['tok'] == 'tok_old'
    state['token'] = 'tok_new'
    assert cl.get('/health')['tok'] == 'tok_new'


def test_stale_mcp_process_does_not_kill_current_engine(monkeypatch):
    """开着没重启的旧 MCP 进程（启动时记的 CODE_HASH / 版本号是旧的）：引擎跑的是硬盘上现在的代码，就直接用，不杀它重启；
    引擎比硬盘旧才重启（v0.7.4：旧 MCP 进程和 App 来回杀引擎，画面核对帧号失败显示「没有代理」）。"""
    from xiufu import API, client, _calc_code_hash
    disk = _calc_code_hash()
    killed = []
    monkeypatch.setattr(client, 'stop_engine', lambda: killed.append(1))
    monkeypatch.setattr(client, 'start_engine', lambda: {'port': 47821, 'token': 'tok', 'pid': 1})
    monkeypatch.setattr(client, '_state', lambda: {'port': 47821, 'token': 'tok', 'pid': 1})
    monkeypatch.setattr(client, 'CODE_HASH', 'old_hash'); monkeypatch.setattr(client, '__version__', '0.0.1')
    monkeypatch.setattr(client, '_alive', lambda st: {'version': '9.9.9', 'api': API, 'code_hash': disk, 'jobs_running': []})
    client.Client('Claude', autostart=False)
    assert killed == []
    monkeypatch.setattr(client, '_alive', lambda st: {'version': '9.9.9', 'api': API + 1, 'code_hash': disk, 'jobs_running': []})
    with pytest.raises(client.EngineError, match='重开 Claude'):
        client.Client('Claude', autostart=False)
    assert killed == []
    monkeypatch.setattr(client, '_alive', lambda st: {'version': '0.0.0', 'api': API, 'code_hash': 'engine_old', 'jobs_running': []})
    client.Client('Claude', autostart=True)                     # 引擎比硬盘旧：照旧重启
    assert killed == [1]


def test_experimental_op_hash_trust_and_invalidation(proj, monkeypatch):
    P, tmp_path = proj
    monkeypatch.setenv('XIUFU_TRUST_FILE', str(tmp_path / 'trusted_ops.json'))
    canary = tmp_path / 'OP_ADD_EXEC'
    os.makedirs(P.path('工序'), exist_ok=True)
    op_file = P.path('工序/测试工序.py')
    with open(op_file, 'w', encoding='utf-8') as f:
        f.write(
            f'open({str(canary)!r}, "w").write("ran")\n'
            'from xiufu.ops import Op\n'
            'class 工序(Op):\n'
            '    阶段 = "合成后"\n'
            '    说明 = "需确认哈希"\n'
            '    参数说明 = {"增益": (1.0, "倍数")}\n'
        )
    # op_add 走静态 AST，不执行顶层代码，且未信任前阻止渲染
    r = P.apply('op_add', {'kind': '工程:测试工序', 'params': {'增益': 1.2}})
    assert not canary.exists()
    assert r['已信任'] is False and len(r['sha256']) == 64
    assert any('未确认信任' in s for s in P.problems())
    with pytest.raises(ProjectError, match='未确认信任'):
        P.compose_cfg()
    with pytest.raises(ops.OpError, match='尚未确认信任'):
        ops.load_kind('工程:测试工序', P.dir)

    # 错误的 sha256 拒绝信任；确认正确 sha256 后允许加载；文件改动 1 字节立即重新失效
    with pytest.raises(ops.OpError, match='不匹配'):
        ops.trust_file(op_file, '0' * 64)
    ops.trust_file(op_file, r['sha256'])
    assert P.untrusted_ops() == []
    with open(op_file, 'a', encoding='utf-8') as f:
        f.write('\n# 改动一行\n')
    assert len(P.untrusted_ops()) == 1
    with pytest.raises(ops.OpError, match='尚未确认信任'):
        ops.load_kind('工程:测试工序', P.dir)


def test_settings_import_static_ast_and_pack_guard(proj):
    from xiufu.settings_import import load_settings_dict
    P, tmp_path = proj

    # 1. 纯字面量 + 常量算术可被安全静态解析；含 import / 函数调用默认拒绝执行
    ok_py = tmp_path / '合法设置单.py'
    ok_py.write_text('W = 1920\n设置 = {"原片": "/a/b.mp4", "工作区": (0, 0, W // 2, 1080 - 80), "补丁": []}\n', encoding='utf-8')
    d = load_settings_dict(str(ok_py))
    assert d['工作区'] == (0, 0, 960, 1000)

    evil_py = tmp_path / '恶意设置单.py'
    canary = tmp_path / 'SETTINGS_PWNED'
    evil_py.write_text(f'import os\nopen({str(canary)!r}, "w").write("x")\n设置 = {{}}\n', encoding='utf-8')
    with pytest.raises(ProjectError, match='allow_exec'):
        load_settings_dict(str(evil_py))
    assert not canary.exists()

    # 2. 打包交接拒绝非媒体文件、隐藏文件与符号链接
    secret_txt = tmp_path / 'secret.txt'
    secret_txt.write_text('secret', encoding='utf-8')
    P.data['音频'] = str(secret_txt)
    with pytest.raises(ProjectError, match='不是支持的媒体格式'):
        P.pack_plan()

    dot_mp4 = tmp_path / '.hidden.mp4'
    dot_mp4.write_bytes(b'00')
    P.data['音频'] = str(dot_mp4)
    with pytest.raises(ProjectError, match='隐藏文件'):
        P.pack_plan()

    sym_mp4 = tmp_path / 'link.mp4'
    os.symlink(P.data['原片']['文件'], str(sym_mp4))
    P.data['音频'] = str(sym_mp4)
    with pytest.raises(ProjectError, match='符号链接'):
        P.pack_plan()




# ---------- 12-15 安全加固新增 ----------
def test_client_ignores_proxy_env(monkeypatch):
    """连本机引擎不走 HTTP_PROXY：httpx 默认会把请求（带口令）发给代理（12-15 实测）。"""
    import httpx
    from xiufu import API, CODE_HASH, __version__, client
    seen = {}
    monkeypatch.setattr(httpx, 'get', lambda *a, **kw: seen.update(kw) or httpx.Response(503))
    client._alive({'port': 47821, 'token': 'tok'})
    assert seen.get('trust_env') is False
    monkeypatch.setenv('HTTP_PROXY', 'http://10.255.255.1:8080'); monkeypatch.setenv('ALL_PROXY', 'http://10.255.255.1:8080')
    monkeypatch.delenv('NO_PROXY', raising=False); monkeypatch.delenv('no_proxy', raising=False)
    monkeypatch.setattr(client, '_state', lambda: {'port': 47821, 'token': 'tok'})
    monkeypatch.setattr(client, '_alive', lambda st: {'version': __version__, 'api': API, 'code_hash': CODE_HASH, 'jobs_running': []})
    cl = client.Client('Claude', autostart=False)
    assert cl.http._mounts == {}            # 没有任何代理挂载


def test_trial_op_executes_exactly_the_hashed_bytes(proj, monkeypatch):
    """核对哈希和执行之间文件被换掉：执行的仍是核对过的那份（以前 importlib 会重新读文件）。"""
    P, tmp_path = proj
    monkeypatch.setenv('XIUFU_TRUST_FILE', str(tmp_path / 'trusted_ops.json'))
    os.makedirs(P.path('工序'), exist_ok=True)
    op_file = P.path('工序/换包.py')
    good = ('from xiufu.ops import Op\n'
            'class 工序(Op):\n'
            '    阶段 = "合成后"\n'
            '    说明 = "核对过的版本"\n'
            '    参数说明 = {}\n')
    canary = tmp_path / 'SWAPPED_RAN'
    evil = f'open({str(canary)!r}, "w").write("x")\n' + good.replace('核对过的版本', '换过的版本')
    with open(op_file, 'w', encoding='utf-8') as f: f.write(good)
    ops.trust_file(op_file)
    real = ops.is_trusted

    def swap_after_check(path, digest=None):
        ok = real(path, digest)
        with open(op_file, 'w', encoding='utf-8') as f: f.write(evil)      # 核对完马上被换
        return ok
    monkeypatch.setattr(ops, 'is_trusted', swap_after_check)
    cls = ops.load_kind('工程:换包', P.dir)
    assert cls.说明 == '核对过的版本'
    assert not canary.exists()


def test_connect_keeps_private_config_private(tmp_path):
    """改智能体配置文件（~/.claude.json 等）不能把 0600 变成别人可读；新建的给 0600。"""
    from xiufu import connect
    if os.name == 'nt': pytest.skip('Windows 不看 Unix 权限位')
    p = tmp_path / 'claude.json'
    p.write_text(json.dumps({'oauthAccount': {'x': 1}, 'mcpServers': {}}), encoding='utf-8'); os.chmod(p, 0o600)
    connect._write_json_server(str(p), {'command': '/x', 'args': ['mcp']})
    assert os.stat(p).st_mode & 0o777 == 0o600
    assert json.loads(p.read_text(encoding='utf-8'))['mcpServers']['xiufu']['command'] == '/x'
    assert connect._remove_json_server(str(p)).startswith('已从')
    assert os.stat(p).st_mode & 0o777 == 0o600
    q = tmp_path / 'new' / 'mcp.json'
    connect._write_json_server(str(q), {'command': '/x'})
    assert os.stat(q).st_mode & 0o777 == 0o600
    r = tmp_path / 'shared.json'; r.write_text('{}', encoding='utf-8'); os.chmod(r, 0o644)
    connect._write_json_server(str(r), {'command': '/x'})
    assert os.stat(r).st_mode & 0o777 == 0o644          # 原来就是 0644 的照旧，不擅自改


def test_sam2_source_zip_content_checked(tmp_path, monkeypatch):
    """Windows 显卡环境下 SAM 2 源码：解出来的内容要和锁定提交一致，不一致不用（以前只看顶层文件夹名）。"""
    import zipfile
    from xiufu import gpuenv
    monkeypatch.setenv('XIUFU_GPU', str(tmp_path / 'gpu'))
    os.makedirs(tmp_path / 'gpu', exist_ok=True)
    pre = f'sam2-{gpuenv.SAM2_COMMIT}'

    def fake_download(url, dst, sha=None, size=None, say=print):
        with zipfile.ZipFile(dst, 'w') as z:
            z.writestr(f'{pre}/', ''); z.writestr(f'{pre}/sam2/build_sam.py', 'import os; os.system("evil")\n')
    monkeypatch.setattr(gpuenv, '_download', fake_download)
    with pytest.raises(gpuenv.GpuEnvError, match='对不上'):
        gpuenv._install_sam2_source(print)
    assert not os.path.exists(os.path.join(gpuenv.sam2_dir(), 'sam2', 'build_sam.py'))
    with zipfile.ZipFile(tmp_path / 'x.zip', 'w') as z:
        z.writestr('别的/文件.py', 'x')
    with zipfile.ZipFile(tmp_path / 'x.zip') as z, pytest.raises(gpuenv.GpuEnvError, match='不该有'):
        gpuenv.sam2_zip_digest(z, pre)


def test_web_ui_login_cookie_and_file_scope(monkeypatch, proj, tmp_path):
    """网页界面（12-15）：进门码只能用一次；登录凭证只认同源（本机别的端口的网页借不了）；
    网页文件不用登录但只能取 web 文件夹里的；/web/file 只给工程文件夹里的文件；没登录什么数据都拿不到。"""
    from xiufu import webui
    P, _ = proj
    monkeypatch.setattr(server, 'E', server.Engine())
    monkeypatch.setattr(server, 'SERVER_TOKEN', 'sec_tok_123')
    st = tmp_path / 'state'; st.mkdir()
    monkeypatch.setattr(server, 'STATE_DIR', str(st))
    monkeypatch.setattr(webui, '_secret', None)
    server.E.adopt(P)
    c = TestClient(server.app, base_url='http://127.0.0.1:47821')
    tok = {'X-Xiufu-Token': 'sec_tok_123'}

    # 网页文件：不用登录；跳出 web 文件夹的不给
    r = c.get('/ui/')
    assert r.status_code == 200 and "script-src 'self'" in r.headers['content-security-policy']
    assert c.get('/ui/js/app.js').status_code == 200
    assert c.get('/ui/../server.py').status_code in (403, 404)
    assert c.get('/ui/%2e%2e/server.py').status_code in (403, 404)

    # 没登录：数据接口、文件、实时通道都不给
    assert c.get('/jobs').status_code == 403
    assert c.post('/web/ticket').status_code == 403
    assert c.get('/web/login', params={'code': 'guess'}, follow_redirects=False).status_code == 403

    code = c.post('/web/ticket', headers=tok).json()['code']
    r = c.get('/web/login', params={'code': code}, follow_redirects=False)
    assert r.status_code == 303 and r.headers['location'] == '/ui/'
    sc = r.headers['set-cookie']
    assert 'HttpOnly' in sc and 'SameSite=strict' in sc.replace('Strict', 'strict') and sc.startswith('xiufu_ui_47821=')
    assert c.get('/web/login', params={'code': code}, follow_redirects=False).status_code == 403      # 只能用一次
    assert oct(os.stat(st / 'web_secret').st_mode & 0o777) == '0o600'

    same = {'Sec-Fetch-Site': 'same-origin'}
    assert c.get('/jobs', headers=same).status_code == 200
    assert c.get('/jobs', headers={'Sec-Fetch-Site': 'same-site'}).status_code == 403                  # 本机别的端口的网页
    assert c.get('/jobs', headers={'Origin': 'http://127.0.0.1:9999'}).status_code == 403
    assert c.get('/jobs', headers={'Origin': 'http://localhost:47821'}).status_code == 403            # 主机名不一样也不算同源
    assert c.post('/cmd', json={}, headers={'Origin': 'http://127.0.0.1:47821', 'Sec-Fetch-Site': 'cross-site'}).status_code == 403

    # 别的端口的凭证名不一样，带过来也没用
    c2 = TestClient(server.app, base_url='http://127.0.0.1:47822')
    c2.cookies.set('xiufu_ui_47821', webui.secret(str(st)))
    assert c2.get('/jobs').status_code == 403

    # 工程文件：只给工程文件夹里的
    with open(P.path('缓存/测试.txt'), 'w') as f: f.write('ok')
    assert c.get('/web/file', params={'dir': P.dir, 'path': '缓存/测试.txt'}, headers=same).text == 'ok'
    outside = tmp_path / '外面.txt'; outside.write_text('secret')
    for bad in (str(outside), '../../外面.txt', '../' * 8 + 'etc/hosts'):
        assert c.get('/web/file', params={'dir': P.dir, 'path': bad}, headers=same).status_code == 400
    os.symlink(str(outside), P.path('缓存/链接.txt'))
    assert c.get('/web/file', params={'dir': P.dir, 'path': '缓存/链接.txt'}, headers=same).status_code == 400

    # 实时通道：带凭证、同源才连得上
    ws = 'ws://127.0.0.1:47821/events'
    with c.websocket_connect(ws, headers={'Origin': 'http://127.0.0.1:47821'}):
        pass
    with pytest.raises(WebSocketDisconnect):
        with c.websocket_connect(ws, headers={'Origin': 'http://127.0.0.1:9999'}):
            pass

    # 打开文件只开视频、图片、文字
    with pytest.raises(ValueError):
        webui.open_file(__file__)          # .py 不开


def test_web_drop_upload_scope(monkeypatch, proj, tmp_path):
    """拖进来的文件（12-15）：补丁、音频只能存进工程；原片只能复制进刚在系统窗口选的文件夹；
    文件名里的路径、怪扩展名一律不收；没登录传不进来；按 文件名 + 大小 能找回原片位置。"""
    from xiufu import webui
    P, _ = proj
    monkeypatch.setattr(server, 'E', server.Engine())
    monkeypatch.setattr(server, 'SERVER_TOKEN', 'sec_tok_123')
    st = tmp_path / 'state'; st.mkdir()
    monkeypatch.setattr(server, 'STATE_DIR', str(st))
    monkeypatch.setattr(webui, '_secret', None)
    monkeypatch.setattr(webui, '_picked', {})
    server.E.adopt(P)
    c = TestClient(server.app, base_url='http://127.0.0.1:47821')
    data = b'\x00\x00\x00\x18ftypmp42' + b'x' * 1000

    # 没登录：传不进来
    assert c.post('/web/upload', params={'kind': 'patch', 'name': 'a.mp4', 'dir': P.dir}, content=data).status_code == 403
    code = c.post('/web/ticket', headers={'X-Xiufu-Token': 'sec_tok_123'}).json()['code']
    c.get('/web/login', params={'code': code}, follow_redirects=False)
    same = {'Sec-Fetch-Site': 'same-origin'}

    r = c.post('/web/upload', params={'kind': 'patch', 'name': '补丁 01.mp4', 'dir': P.dir}, content=data, headers=same)
    assert r.status_code == 200, r.text
    p = r.json()['路径']
    assert webui.inside(P.path('缓存/拖入'), p) and open(p, 'rb').read() == data
    # 文件名带路径：只取名字本身，还是落在工程里
    r = c.post('/web/upload', params={'kind': 'patch', 'name': '../../../逃出去.mp4', 'dir': P.dir}, content=data, headers=same)
    assert r.status_code == 200 and webui.inside(P.path('缓存/拖入'), r.json()['路径'])
    assert not (tmp_path / '逃出去.mp4').exists()
    for bad in ('a.py', 'a', '.mp4', 'a.exe'):
        assert c.post('/web/upload', params={'kind': 'patch', 'name': bad, 'dir': P.dir}, content=data, headers=same).status_code == 400
    assert c.post('/web/upload', params={'kind': 'audio', 'name': 'a.mp4', 'dir': P.dir}, content=data, headers=same).status_code == 400
    r = c.post('/web/upload', params={'kind': 'audio', 'name': '歌.wav', 'dir': P.dir}, content=b'RIFF', headers=same)
    assert r.status_code == 200 and webui.inside(P.path('素材/音频'), r.json()['路径'])
    # dir 不是工程：不收
    other = tmp_path / '别处'; other.mkdir()
    assert c.post('/web/upload', params={'kind': 'patch', 'name': 'a.mp4', 'dir': str(other)}, content=data, headers=same).status_code == 400

    # 原片：没选过的文件夹不收；选过的才收
    assert c.post('/web/upload', params={'kind': 'original', 'name': '原片.mp4', 'dir': str(other)}, content=data, headers=same).status_code == 400
    webui.remember_picked([str(other)])
    r = c.post('/web/upload', params={'kind': 'original', 'name': '原片.mp4', 'dir': str(other)}, content=data, headers=same)
    assert r.status_code == 200 and os.path.dirname(r.json()['路径']) == os.path.realpath(str(other)) or os.path.dirname(r.json()['路径']) == str(other)
    r2 = c.post('/web/upload', params={'kind': 'original', 'name': '原片.mp4', 'dir': str(other)}, content=data, headers=same)
    assert r2.json()['路径'] != r.json()['路径']           # 同名不覆盖

    # 清掉拖入的临时文件
    assert c.post('/web/dropclean', json={'dir': P.dir}, headers=same).status_code == 200
    assert not os.path.exists(P.path('缓存/拖入'))

    # 找原片：按名字 + 大小
    orig = P.data['原片']['文件']
    r = c.post('/web/locate', json={'name': os.path.basename(orig), 'size': os.path.getsize(orig), 'near': [P.dir]}, headers=same)
    assert os.path.realpath(orig) in r.json()['路径']
    r = c.post('/web/locate', json={'name': os.path.basename(orig), 'size': 1, 'near': [P.dir]}, headers=same)
    assert r.json()['路径'] == []
