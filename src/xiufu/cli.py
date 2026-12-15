"""命令行：xiufu <命令>。除 serve / mcp / engine 外都通过引擎服务（没开就自动开）。

  xiufu new 原片 [--dir 工程] [--shot 15镜]        新建工程（默认在原片旁边建「修复工程」）
  xiufu import-settings 设置单.py --dir 工程       旧设置单转工程
  xiufu status 工程                               工程概况
  xiufu patch 工程 段1 [段2 ...] [--name 名字]     导入补丁（自动改名）
  xiufu solve 工程 [--patch 0]                     一键求解：认补丁/测量 → 自动替换区、清晰度、调色、多段拼接
  xiufu measure 工程 [--patch 0] [--no-apply]      测量（默认把起点、变换填进补丁）
  xiufu set 工程 路径 JSON值                       改参数，如：xiufu set 工程 补丁.0.替换区 '[[1400,236,2200,1680]]'
  xiufu undo 工程 / xiufu redo 工程 / xiufu history 工程
  xiufu cmd 工程 命令 'JSON参数'                   任意工程命令，如：xiufu cmd 工程 box_add '{"orient":"竖","rect":[1200,0,1215]}'
  xiufu boxes 工程                                看导出框和颜色块
  xiufu audio 工程 音频文件 [--start 秒]           原片没音轨时设音频（start = 原片第 0 帧对应音频的第几秒）
  xiufu plan 工程 --box 1 --platform Flow [--in N --out N]          看分段
  xiufu export 工程 --box 1 --platform H3|Flow|SD2.5 [--in N --out N] [--bitrate 80M]   导出生成素材
  xiufu depth setup|status                         深度环境（Depth-Anything-V2-Small，锁死；建在 ~/.cache/xiufu_depth）
  xiufu face-env setup|status                      Windows 找脸环境（MediaPipe；Mac 用系统自带 Vision，不用装）
  xiufu gpu-env setup|status                       Windows 显卡环境（SAM 2 手画遮罩跟踪 + 转深度共用，按显卡装 CUDA 版 torch）
  xiufu upscale 工程 ['JSON设置'] [--plan]          提升画质素材（@视频1：人头模糊+深度 / 全帧深度 / 原片），--plan 只看不跑
  xiufu proxy 工程                                生成代理文件（给 Mac 程序播放）
  xiufu track 工程 --block 1 --frame 120 --point 1800,950   颜色块跟踪点（引擎逐帧跟，结果写成关键帧）
  xiufu align 工程 / xiufu samples 工程 [帧 ...] / xiufu render 工程   （加 --no-wait 只提交不等）
  xiufu frame 工程 层 帧号 -o 图.png [--roi x,y,w,h]
  xiufu job 任务号 / xiufu wait 任务号
  xiufu engine status|stop|restart
  xiufu ui [--print]                              打开操作界面（网页版；Windows 用 Edge 独立窗口，--print 只打印一次性地址）
  xiufu serve                                     前台跑引擎服务（调试用）
  xiufu mcp                                       MCP stdio 服务（给 Claude Code / Codex 配置用）
"""
import argparse, json, os, subprocess, sys


def open_ui(url):
    """Windows：Edge 应用模式（没有地址栏、标签页，像一个软件）；没有 Edge 就用默认浏览器。Mac：有 Chrome 用它的应用模式。"""
    import shutil, webbrowser
    from . import plat
    if plat.IS_WIN:
        for exe in (shutil.which('msedge'),
                    os.path.expandvars(r'%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe'),
                    os.path.expandvars(r'%ProgramFiles%\Microsoft\Edge\Application\msedge.exe')):
            if exe and os.path.exists(exe):
                subprocess.Popen([exe, f'--app={url}'], creationflags=getattr(subprocess, 'CREATE_NO_WINDOW', 0)); return
    else:
        chrome = '/Applications/Google Chrome.app'
        if os.path.exists(chrome):
            subprocess.Popen(['open', '-na', chrome, '--args', f'--app={url}']); return
    webbrowser.open(url)


def _p(x):
    print(json.dumps(x, ensure_ascii=False, indent=1))


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] in ('-h', '--help'): print(__doc__); return
    c0 = argv[0]
    if c0 == 'serve':
        from .server import main as m; sys.argv = ['xiufu-serve'] + argv[1:]; return m()
    if c0 == 'mcp':
        from .mcp_server import main as m; return m()
    if c0 == 'connect':          # 连接 Claude Code / Codex（--show 只看要写什么）
        from .connect import main as m; return m(argv[1:])
    if c0 in ('depth', 'face-env', 'gpu-env'):     # 装环境：不经引擎（setup 要装东西，可能很久）
        from . import depth, facedet, gpuenv
        mod = {'depth': depth, 'face-env': facedet, 'gpu-env': gpuenv}[c0]
        sub = argv[1] if len(argv) > 1 else 'status'
        try:
            _p(mod.setup(say=lambda m: print(m, flush=True)) if sub == 'setup' else mod.status())
        except (depth.DepthError, facedet.FaceEnvError, gpuenv.GpuEnvError) as e:
            print(f'没装好：{e}', file=sys.stderr); sys.exit(1)
        except subprocess.CalledProcessError as e:
            print(f'没装好：{" ".join(map(str, e.cmd[:3]))} … 出错（返回 {e.returncode}）；检查网络后再运行一次', file=sys.stderr); sys.exit(1)
        except OSError as e:          # 断网、下载中断、磁盘满
            print(f'没装好：{e}；检查网络和磁盘空间后再运行一次（下好的不会重下）', file=sys.stderr); sys.exit(1)
        return
    from .client import Client, EngineError, _alive, _state, start_engine, stop_engine
    if c0 == 'ui':           # 打开网页界面：向引擎要一次性进门码（30 秒内有效），用它打开登录页
        c = Client()
        url = f'{c.base}/web/login?code={c.post("/web/ticket", {})["code"]}'
        if '--print' in argv: print(url); return
        open_ui(url); return
    if c0 == 'engine':
        redact = lambda d: {k: ('***' if k == 'token' else v) for k, v in d.items()} if isinstance(d, dict) else d
        sub = argv[1] if len(argv) > 1 else 'status'
        if sub == 'stop': print('已停' if stop_engine() else '本来就没开'); return
        if sub == 'restart': stop_engine(); _p(redact(start_engine())); return
        st = _state(); _p({'state': redact(st), 'health': st and _alive(st)}); return

    ap = argparse.ArgumentParser(prog='xiufu')
    sp = ap.add_subparsers(dest='cmd', required=True)
    a = sp.add_parser('new'); a.add_argument('original'); a.add_argument('--dir'); a.add_argument('--shot'); a.add_argument('--audio')
    a = sp.add_parser('import-settings'); a.add_argument('settings'); a.add_argument('--dir', required=True)
    a.add_argument('--allow-exec', action='store_true', help='允许执行含动态语句的旧设置单（须先人工审阅代码安全）')
    a = sp.add_parser('trust'); a.add_argument('project'); a.add_argument('kind', help='试验工序，如 工程:加亮')
    a.add_argument('--sha256', required=True, help='审阅确认后的完整 64 位脚本 sha256')
    a = sp.add_parser('status'); a.add_argument('project')
    a = sp.add_parser('patch'); a.add_argument('project'); a.add_argument('files', nargs='+'); a.add_argument('--name')
    a = sp.add_parser('measure'); a.add_argument('project'); a.add_argument('--patch', type=int, default=0)
    a.add_argument('--no-apply', action='store_true'); a.add_argument('--no-wait', action='store_true')
    a = sp.add_parser('set'); a.add_argument('project'); a.add_argument('path'); a.add_argument('value')
    a = sp.add_parser('upscale'); a.add_argument('project'); a.add_argument('params', nargs='?', default='{}')
    a.add_argument('--plan', action='store_true'); a.add_argument('--no-wait', action='store_true')
    for n in ('undo', 'redo', 'history', 'align', 'render', 'boxes', 'proxy'):
        a = sp.add_parser(n); a.add_argument('project'); a.add_argument('--no-wait', action='store_true')
    a = sp.add_parser('cmd'); a.add_argument('project'); a.add_argument('name'); a.add_argument('args', nargs='?', default='{}')
    a = sp.add_parser('solve'); a.add_argument('project'); a.add_argument('--patch', type=int, default=0)
    a.add_argument('--no-wait', action='store_true')
    a = sp.add_parser('track'); a.add_argument('project'); a.add_argument('--block', type=int, required=True)
    a.add_argument('--frame', type=int, required=True); a.add_argument('--point', required=True); a.add_argument('--no-wait', action='store_true')
    a = sp.add_parser('face'); a.add_argument('project'); a.add_argument('--box', type=int); a.add_argument('--render', action='store_true')
    a.add_argument('--no-wait', action='store_true')
    a = sp.add_parser('face-render'); a.add_argument('project'); a.add_argument('--no-wait', action='store_true')
    a = sp.add_parser('audio'); a.add_argument('project'); a.add_argument('file', nargs='?', default='')
    a.add_argument('--start', type=float, default=0.0)
    for n in ('plan', 'export'):
        a = sp.add_parser(n); a.add_argument('project'); a.add_argument('--box', type=int, required=True)
        a.add_argument('--platform', required=True, help='H3 / Flow / Seedance2.5（SD2.5）')
        a.add_argument('--max-sec', type=float, default=None, help='单段最长秒数（0 = 整条不切分；不填按平台默认）')
        a.add_argument('--cuts', default='', help='手动切分时间点（秒，多个用逗号隔开，如 "6" 或 "6,14"）')
        a.add_argument('--in', dest='in_frame', type=int); a.add_argument('--out', dest='out_frame', type=int)
        a.add_argument('--bitrate'); a.add_argument('--no-wait', action='store_true')
    a = sp.add_parser('samples'); a.add_argument('project'); a.add_argument('frames', nargs='*', type=int)
    a.add_argument('--no-wait', action='store_true')
    a = sp.add_parser('frame'); a.add_argument('project'); a.add_argument('layer'); a.add_argument('n', type=int)
    a.add_argument('-o', required=True); a.add_argument('--roi'); a.add_argument('--max-side', type=int, default=1600)
    a = sp.add_parser('job'); a.add_argument('id')
    a = sp.add_parser('wait'); a.add_argument('id'); a.add_argument('--timeout', type=float, default=1800)
    a = ap.parse_args(argv)

    C = Client(os.environ.get('XIUFU_SOURCE', 'Peter'))

    def job(type, args):
        j = C.job(a.project, type, args)
        if getattr(a, 'no_wait', False): return j
        print(f'任务 {j["id"]} 已提交，等结果……', file=sys.stderr)
        while True:
            j = C.wait(j['id'], 600)
            if j['state'] not in ('queued', 'running'): return j

    try:
        if a.cmd == 'new':
            d = a.dir or os.path.join(os.path.dirname(os.path.abspath(a.original)), '修复工程')
            _p(C.post('/project/create', {'original': os.path.abspath(a.original), 'dir': os.path.abspath(d), 'shot': a.shot,
                                          'audio': a.audio and os.path.abspath(a.audio), 'source': C.source}))
        elif a.cmd == 'import-settings':
            _p(C.post('/project/import_settings', {'settings': os.path.abspath(a.settings), 'dir': os.path.abspath(a.dir),
                                                   'source': C.source, 'allow_exec': a.allow_exec}))
        else:
            a.project = os.path.abspath(a.project) if hasattr(a, 'project') else None
            if a.cmd == 'status': _p(C.get('/project/status', dir=a.project))
            elif a.cmd == 'trust': _p(C.post('/ops/trust', {'dir': a.project, 'kind': a.kind, 'sha256': a.sha256, 'source': C.source}))
            elif a.cmd == 'patch': _p(C.cmd(a.project, 'patch_import', {'files': [os.path.abspath(f) for f in a.files], 'name': a.name}))
            elif a.cmd == 'set': _p(C.cmd(a.project, 'param_set', {'path': a.path, 'value': json.loads(a.value)}))
            elif a.cmd == 'undo': _p(C.cmd(a.project, 'undo'))
            elif a.cmd == 'redo': _p(C.cmd(a.project, 'redo'))
            elif a.cmd == 'cmd': _p(C.cmd(a.project, a.name, json.loads(a.args)))
            elif a.cmd == 'boxes': _p(C.get('/project/get', dir=a.project, path='导出框'))
            elif a.cmd == 'audio': _p(C.cmd(a.project, 'audio_set', {'file': a.file and os.path.abspath(a.file), 'start': a.start}))
            elif a.cmd == 'plan': _p(C.get('/export/plan', dir=a.project, box=a.box, platform=a.platform,
                                           in_frame=a.in_frame, out_frame=a.out_frame, max_sec=a.max_sec, cuts=a.cuts))
            elif a.cmd == 'export': _p(job('export', {'box': a.box, 'platform': a.platform, 'in_frame': a.in_frame,
                                                      'out_frame': a.out_frame, 'bitrate': a.bitrate, 'max_sec': a.max_sec,
                                                      'cuts': a.cuts or None}))
            elif a.cmd == 'proxy': _p(job('proxy', {}))
            elif a.cmd == 'upscale':
                _p(C.get('/upscale/plan', dir=a.project, params=a.params) if a.plan else job('upscale', {'params': json.loads(a.params)}))
            elif a.cmd == 'solve': _p(job('solve', {'patch': a.patch}))
            elif a.cmd == 'track': _p(job('track', {'block': a.block, 'frame': a.frame,
                                                    'point': [float(v) for v in a.point.split(',')]}))
            elif a.cmd == 'face': _p(job('face', {'box': a.box, 'render': a.render}))
            elif a.cmd == 'face-render': _p(job('face_render', {}))
            elif a.cmd == 'history': _p(C.get('/project/history', dir=a.project))
            elif a.cmd == 'measure': _p(job('measure', {'patch': a.patch, 'auto_apply': not a.no_apply}))
            elif a.cmd == 'align': _p(job('align', {}))
            elif a.cmd == 'samples': _p(job('samples', {'frames': a.frames or None}))
            elif a.cmd == 'render': _p(job('full', {}))
            elif a.cmd == 'frame':
                b = C.get('/frame', dir=a.project, layer=a.layer, n=a.n, roi=a.roi or '', max_side=a.max_side)
                open(a.o, 'wb').write(b); print(a.o)
            elif a.cmd == 'job': _p(C.get(f'/job/{a.id}'))
            elif a.cmd == 'wait': _p(C.wait(a.id, a.timeout))
    except EngineError as e:
        print('✗', e, file=sys.stderr); sys.exit(1)


if __name__ == '__main__':
    main()
