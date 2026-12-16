"""引擎服务：python -m xiufu.server [--port 47821]

本机 HTTP + WebSocket。界面、命令行、MCP（Claude / Codex）都通过它读写工程：
- 同一个工程只在这个进程里打开（文件锁），所有修改排队经 Project.apply，带来源和版本号
- 耗时的活放进任务队列，一次跑一个，每个任务单独开进程（xiufu.worker）
- 工程改动、任务进度通过 /events（WebSocket）推给界面
运行状态写在 ~/Library/Application Support/视频修复工具/engine.json（端口、进程号、版本）。
"""
import argparse, asyncio, collections, datetime, glob, hmac, json, os, re, secrets, shutil, socket, subprocess, sys, threading, time, urllib.parse, uuid

from fastapi import Body, FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi import Request
from fastapi.responses import FileResponse, RedirectResponse, Response

from . import API, CODE_HASH, __version__, auto, depth, export, face, handmask, keying, naming, ops, plat, platforms, proxy, reference, review, sam, solve, track, upscale
from .client import STATE_DIR, STATE_FILE
from .frames import block_alpha_png, cfg_hash, frame_png, luma_blocks
from .project import ConflictError, LockedError, Project, ProjectError
from .settings_import import import_settings
from . import tools, webui
from .tools import ffmpeg_status

JOB_TYPES = ('measure', 'align', 'samples', 'full', 'export', 'proxy', 'track', 'auto', 'solve', 'asset', 'qc', 'pack', 'hand', 'preview', 'region_track', 'face', 'face_render', 'upscale', 'upscale_blur_track', 'web')
# 任务的参数说明（/help 给智能体看；MCP 的通用转发工具 engine_job 靠它，软件加了新任务旧窗口也能用）
JOB_DOC = {
    'measure': '老办法测量第 patch 个补丁（起点、空间映射、难帧）。args: patch=0, auto_apply=True',
    'align': '按当前设置核对时间对齐和清晰度比。args: 无',
    'samples': '渲样张。args: frames=[帧号]（不给取首、1/4、中、3/4、尾）, steps=False（True：每道工序之后的画面和证据图也存）',
    'full': '出整条成片到 成片/ZB_日期_镜号修复_Vn.mp4。args: 无',
    'region_track': '「整段·跟着人动」的替换区修改跟踪（SAM 2）：第 帧 画的笔画当提示，往前往后逐帧跟，之后每一帧按跟出来的形状加减替换区（可撤销）。args: patch, item',
    'preview': '出预览：和出成片同一套合成，硬件 HEVC 快速编码到 工程/缓存/预览/（只留最新一条），给人在界面上整段播一遍看（人工审核）。args: 无',
    'export': '导出生成素材。args: box, platform=H3|Flow|Seedance2.5, in_frame, out_frame, bitrate',
    'proxy': '生成播放用代理。args: web=true（网页界面用的 H.264 全 I 帧；Windows 的代理本来就是）',
    'web': '网页界面用的预览片（H.264 全 I 帧，浏览器都能播、能逐帧）。args: what=预览',
    'track': '颜色块跟踪点。args: block, frame, point=[x, y]',
    'hand': '手画遮罩跟踪（SAM 2）：把颜色块 block 每个提示帧画的形状当提示，往后往前逐帧跟，结果登记成素材「手画N」，颜色块按它逐帧涂（可撤销）。args: block',
    'face': '人脸涂绿·找脸（逐帧找脸：Mac 用 Vision、Windows 用 MediaPipe → 连成每个人的轨迹 → 边上半张脸、进出画自动处理），结果写进工程「人脸」（每个人默认都涂，可撤销）。'
            'args: box=导出框编号（给了就在这个框里加一块人脸颜色块，导出 Flow / H3 时涂好）, render=true（接着整幅出片，= 一键）',
    'face_render': '人脸涂绿·整幅出片：按工程「人脸」现在的设置把整条原片的脸涂成绿椭圆（YUV 直接改，脸外逐位不动），'
                   'H.265 10 位 crf 4 → 导出/ZB_日期_镜号绿脸NN.mp4（给 Kling 等直接用整条）。args: 无',
    'upscale': '提升画质素材（给 Seedance 2.5 的 @视频1）：人头模糊 + 其余深度 / 全帧深度 / 原片，Depth-Anything-V2-Small（锁死，Apache-2.0）。'
               'args: params={路线, 模糊档 0–10（7 = σ5 @768 高）, 模糊σ, 羽化σ, 人头={来源: Vision|Haar, 配置}, 范围=[入点,出点], 深度, 平台, 编码}'
               '（不给的用工程里 upscale_set 存的设置）。出 提升画质/ZB_日期_镜号提升画质NN(_段).mp4 + _6帧验收.jpg + _报告.json，超过平台单条最长自动分段',
    'upscale_blur_track': '转深度手涂模糊选区逐帧跟踪（特征点跟踪，每块手涂区单独跟、保持手涂形状；后面帧上补涂/擦 = 修正，可撤销）。args: 无（model 参数已不用，传了也忽略）',
    'auto': '只做自动求解（替换区、清晰度、调色、拼接），不重新认补丁。args: patch=0',
    'solve': '一键求解：认补丁或测量 → 自动求解。args: patch=0',
    'pack': '打包交接：工程外的原片、音频、素材拷进工程文件夹（原片/、音频/、素材外部/），路径改到里面，写 交接说明.md；之后整个文件夹拷给别人就能接着做。args: 无',
    'qc': '审片（review.py）：去运动跳变 / 漂移 / 抖动、动作对不上、接缝两侧差、越界改动、和旧版的改动图与三分类（新出现 / 两版都有 / 消失）、九宫格；'
          '成片接缝修整工程另外量原来的四项验收。args: video=成片（不给 = 最新一版）, old=旧版（不给 = 上一版；"无" = 不比）, '
          'regions={名: [x0,y0,x1,y1]} 另外要看的框, frames=[九宫格的 3 个帧号]。结果在 工程/审片/<成片名>_<任务号>/，qc_get 取细节',
    'asset': '做素材。args: name, params={种类: 遮罩跟踪（默认，SAM 2：画面, 裁切, 对象, 提示, 第二遍, 模型=大|中|小；见 sam.py）| 参考片（文件, 裁切, 缩放=自动, 解码=标准）'
             '| 抠像（Fusion Delta Keyer：幕色=自动或[R,G,B], 低阈=0.05, 高阈, 预模糊, 实心遮罩=[素材名#对象], 实心内缩=6, GPU=true；见 keying.py）'
             '| 替换区反推（参考片=素材名, 排除=[[x0,y0,x1,y1]...], 间隔=8, 窗口=61, 门槛=1.0）；见 reference.py}',
}


# 任务跑完后引擎自己调用的记账命令：智能体不直接发（engine_cmd 会拒绝）
INTERNAL_CMDS = {'upscale_record', 'upscale_blur_track_apply', 'face_apply', 'region_track_apply', 'export_record', 'version_add', 'measure_record', 'track_apply', 'hand_track_apply', 'solve_apply', 'auto_apply', 'settings_apply'}


def help_doc():
    """引擎能做的全部事：工程命令（名字、参数、说明）、任务种类、工序种类。"""
    import inspect
    cmds = []
    for k in sorted(dir(Project)):
        if not k.startswith('_cmd_'): continue
        f = getattr(Project, k)
        ps = [(n, None if p.default is inspect._empty else p.default) for n, p in list(inspect.signature(f).parameters.items())[2:]
              if p.kind not in (p.VAR_KEYWORD, p.VAR_POSITIONAL)]
        if k[5:] in INTERNAL_CMDS: continue
        cmds.append({'命令': k[5:], '参数': [n if d is None else f'{n}={d!r}' for n, d in ps],
                     '说明': inspect.getdoc(f) or ''})
    return {'版本': __version__, '接口': API, '命令': cmds, '任务': JOB_DOC,
            '说明': '改工程：engine_cmd(project, 命令, 参数)；跑任务：engine_job(project, 任务, 参数) 再 job_wait。工序种类和参数看 op_kinds'}


def _stamp():
    return datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S')


class Engine:
    def __init__(self):
        self.projects, self.plocks = {}, {}
        self.jobs, self.queue = {}, collections.deque()
        self.cv = threading.Condition()
        self.listeners = set()
        self.procs = {}
        self.agents = {}
        self._agent_emit = {}
        threading.Thread(target=self._runner, daemon=True).start()

    ACTION_NAMES = {
        '/mcp/ping': '在线待命', '/project/status': '查看状态', '/project/get': '读取工程', '/project/create': '新建工程',
        '/export/plan': '预览导出分段', '/upscale/plan': '预览转深度', '/frame': '查看帧画面', '/frame/compose': '查看合成帧',
        '/help': '查询接口', '/qc/get': '读取审片', '/platforms': '查询平台',
    }

    def note_agent(self, source, action='', emit=True):
        if not source or source == 'Peter': return
        now = time.time()
        label = self.ACTION_NAMES.get(action, action or '调用中')
        prev = self.agents.get(source) or {}
        if label == '在线待命' and prev.get('动作') and prev.get('动作') != '在线待命' and now - prev.get('时间戳', 0) < 30:
            label = prev['动作']
        self.agents[source] = {'时间': _stamp(), '时间戳': round(now, 1), '动作': label}
        if emit and now - self._agent_emit.get(source, 0) >= 1.5:
            self._agent_emit[source] = now
            self.broadcast({'type': 'mcp_active', 'source': source, 'time': self.agents[source]['时间'],
                            'ts': self.agents[source]['时间戳'], 'action': label})

    # ---------- 工程 ----------
    def open(self, dir):
        dir = os.path.abspath(dir)
        if dir not in self.projects:
            self.projects[dir] = Project(dir)
            self.plocks[dir] = threading.Lock()
        return self.projects[dir]

    def adopt(self, P):
        self.projects[P.dir] = P; self.plocks[P.dir] = threading.Lock()
        return P

    def cmd(self, dir, cmd, args, source, base_rev=None):
        self.note_agent(source, cmd, emit=False)
        P = self.open(dir)
        with self.plocks[P.dir]:
            r = P.apply(cmd, args, source, base_rev)
        self.broadcast({'type': 'project', 'dir': P.dir, 'rev': P.rev, 'cmd': cmd, 'source': source})
        return r

    # ---------- 事件 ----------
    def broadcast(self, msg):
        for loop, q in list(self.listeners):
            loop.call_soon_threadsafe(q.put_nowait, msg)

    # ---------- 任务 ----------
    def submit(self, dir, type, args, source):
        self.note_agent(source, type, emit=False)
        if type not in JOB_TYPES: raise ProjectError(f'没有这种任务：{type}（可选 {", ".join(JOB_TYPES)}）')
        ff = ffmpeg_status()
        if not ff['可用']: ff = ffmpeg_status(refresh=True)          # 可能刚装好
        if not ff['可用']: raise ProjectError(f'{ff["问题"]}：{tools.INSTALL_HINT}')
        P = self.open(dir)
        jid = datetime.datetime.now().strftime('%m%d-%H%M%S-') + uuid.uuid4().hex[:4]
        d = P.data
        if type == 'proxy':
            wargs = proxy.job_args(P, web=bool(args.get('web')))
        elif type == 'web':
            pv = preview_info(P)['预览']
            try: wargs = webui.web_job_args(P, args.get('what', '预览'), pv and pv['存在'] and pv['文件'])
            except ValueError as e: raise ProjectError(str(e))
        elif type == 'track':
            try: wargs = track.job_args(P, args.get('block'), args.get('frame'), args.get('point'))
            except (ValueError, TypeError) as e: raise ProjectError(str(e))
        elif type == 'hand':
            try: wargs = handmask.job_args(P, args.get('block'), jid)
            except (ValueError, TypeError, KeyError) as e: raise ProjectError(f'手画遮罩跟踪参数不对：{type(e).__name__} {e}')
        elif type in ('face', 'face_render'):
            from .compose import color_of
            o = d['原片']
            wargs = {k2: o[k] for k, k2 in (('文件', '原片'), ('宽', '宽'), ('高', '高'), ('帧数', '帧数'), ('帧率', '帧率'))}
            wargs['色彩'] = color_of(o['文件'])
            tmp = os.path.join(P.dir, '导出', f'.tmp_{jid}.mp4')
            if type == 'face':
                roi = None
                if args.get('box') is not None:
                    b = P._box(d, args['box'])
                    roi = list(b['框'])
                wargs.update({'out_det': os.path.join(P.dir, '缓存', '人脸', f'检测_{jid}.json'), 'box': args.get('box'), 'roi': roi,
                              'render': tmp if args.get('render') else None, 'outs': [tmp] if args.get('render') else []})
            else:
                m = P.face_model()
                if not any(p['涂'] for p in m.people): raise ProjectError('人脸涂绿：每个人都设成了不涂')
                wargs.update({'人脸椭圆': face.ells_table(m), 'out': tmp, 'outs': [tmp]})
        elif type == 'region_track':
            try: wargs = region_track_args(P, int(args.get('patch', 0)), int(args.get('item')), jid)
            except (ValueError, TypeError, KeyError, IndexError) as e: raise ProjectError(f'跟踪参数不对：{type(e).__name__} {e}')
        elif type == 'solve':
            try: wargs = solve.job_args(P, int(args.get('patch', 0)))
            except (ValueError, TypeError, IndexError) as e: raise ProjectError(str(e))
            wargs['out'] = os.path.join(P.dir, '测量', f'求解_{jid}')
        elif type == 'auto':
            try: wargs = auto.job_args(P, int(args.get('patch', 0)))
            except (ValueError, TypeError, IndexError) as e: raise ProjectError(str(e))
            wargs['out'] = os.path.join(P.dir, '测量', f'自动_{jid}')
        elif type == 'upscale':    # 参数、深度环境先核对，有问题马上报
            try: wargs = upscale.job_args(P, args.get('params') or {}, jid)
            except (upscale.UpscaleError, ValueError, TypeError, KeyError, OSError) as e: raise ProjectError(str(e))
        elif type == 'upscale_blur_track':
            try: wargs = upscale.blur_track_job_args(P, jid, model=args.get('model'))
            except (upscale.UpscaleError, ValueError, TypeError, KeyError, OSError) as e: raise ProjectError(str(e))
        elif type == 'export':     # 先在这里检查、算好分段，有问题马上报，不进队列
            try:
                ea = export.job_args(P, args.get('box'), args.get('platform'), args.get('in_frame'), args.get('out_frame'),
                                     args.get('bitrate'), args.get('max_sec'), args.get('cuts'))
            except (export.ExportError, ValueError) as e: raise ProjectError(str(e))
            wargs = {'args': ea, 'outs': [os.path.join(P.dir, '导出', f'.tmp_{jid}_{k + 1}.mp4') for k in range(len(ea['段']))]}
        elif type == 'pack':
            wargs = {'plan': P.pack_plan(), 'dir': P.dir, 'missing': P.missing(), 'version': __version__, '镜号': d['镜号'],
                     '工序': [o['种类'] for o in d.get('工序') or []], '素材': [(a['名字'], a['种类']) for a in d.get('素材') or []]}
        elif type == 'asset':      # 遮罩跟踪（SAM 2）：参数在这里先核对，有问题马上报
            try:
                pa = args.get('params') or {}
                wargs = (reference.job_args(P, args.get('name'), pa, jid) if pa.get('种类') in ('参考片', '替换区反推')
                         else keying.job_args(P, args.get('name'), pa, jid) if pa.get('种类') == '抠像'
                         else sam.job_args(P, args.get('name'), pa, jid))
            except (ValueError, TypeError, KeyError, IndexError) as e: raise ProjectError(f'遮罩跟踪参数不对：{type(e).__name__} {e}')
        elif type == 'qc':         # 审片：这版、旧版各按出片时的设置；参数有问题马上报
            try: wargs = review.job_args(P, args, jid)
            except (ValueError, TypeError, KeyError) as e: raise ProjectError(f'审片参数不对：{type(e).__name__} {e}')
        elif type == 'measure':
            i = args.get('patch', 0)
            out = os.path.join(P.dir, '测量', jid)
            wargs = {'orig': d['原片']['文件'], 'patches': [P.path(s['文件']) for s in d['补丁'][i]['段']],
                     'out': out, 'audio': d.get('音频')}
        else:
            wargs = {'cfg': P.compose_cfg()}
            if type == 'samples':
                n = d['原片']['帧数']
                fr = args.get('frames') or [0, n // 4, n // 2, 3 * n // 4, n - 1]
                wargs['frames'] = sorted({int(x) for x in fr if 0 <= int(x) < n})
                wargs['out'] = os.path.join(P.dir, '样张', jid)
                if args.get('steps'): wargs['steps'] = True      # 带步骤：每道工序之后的画面和证据图也存下来
            elif type == 'full':
                wargs['out'] = os.path.join(P.dir, '成片', f'.tmp_{jid}' + ('.mov' if d['出片'].get('方式') == '透明' else '.mp4'))
            elif type == 'preview':
                if d['出片'].get('方式') in ('YUV增量', '透明'): raise ProjectError(f'出片方式「{d["出片"]["方式"]}」不出预览：直接渲样张、出成片')
                wargs['out'] = os.path.join(P.dir, '缓存', '预览', f'预览_{jid}.mp4')
                wargs['指纹'] = cfg_hash(wargs['cfg'])
        job = {'id': jid, 'dir': P.dir, 'type': type, 'args': args, 'source': source, 'rev': P.rev,
               'state': 'queued', 'progress': None, 'result': None, 'error': None, 'created': _stamp(),
               'started': None, 'ended': None, 'log': os.path.join(P.dir, '日志', '任务', f'{jid}.log'), '_w': wargs}
        with self.cv:
            self.jobs[jid] = job; self.queue.append(jid); self.cv.notify_all()
        self.broadcast(self.job_event(job))
        return self.job_view(job)

    def job_event(self, job):
        """推给界面的任务事件：type 固定是 job，任务种类放在 job_type（job_view 里的 type 会把事件类型盖掉）。"""
        v = self.job_view(job)
        return {**v, 'type': 'job', 'job_type': v['type']}

    def job_view(self, job):
        v = {k: v for k, v in job.items() if not k.startswith('_')}
        with self.cv:
            v['queue_position'] = list(self.queue).index(job['id']) + 1 if job['id'] in self.queue else 0
        return v

    def wait(self, jid, timeout):
        end = time.time() + timeout
        with self.cv:
            while self.jobs[jid]['state'] in ('queued', 'running') and time.time() < end:
                self.cv.wait(min(1.0, max(0.01, end - time.time())))
        return self.job_view(self.jobs[jid])

    def cancel(self, jid):
        with self.cv:
            job = self.jobs[jid]
            if job['state'] == 'queued':
                self.queue.remove(jid); job['state'] = 'cancelled'; job['ended'] = _stamp(); self.cv.notify_all()
        p = self.procs.get(jid)
        if p and p.poll() is None: p.kill()
        return self.job_view(job)

    def _runner(self):
        while True:
            with self.cv:
                while not self.queue: self.cv.wait()
                jid = self.queue.popleft(); job = self.jobs[jid]
                job['state'] = 'running'; job['started'] = _stamp()
            self.broadcast(self.job_event(job))
            try:
                self._run(job)
            except Exception as e:
                job['state'], job['error'] = 'failed', f'{type(e).__name__}: {e}'
            job['ended'] = _stamp()
            with self.cv: self.cv.notify_all()
            self.broadcast(self.job_event(job))

    def _run(self, job):
        os.makedirs(os.path.dirname(job['log']), exist_ok=True)
        jf = job['log'][:-4] + '.json'
        with open(jf, 'w', encoding='utf-8') as f:
            json.dump({'id': job['id'], 'type': job['type'], 'args': job['_w'], 'rev': job['rev']}, f, ensure_ascii=False)
        p = subprocess.Popen([sys.executable, '-m', 'xiufu.worker', jf], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                             text=True, bufsize=1)
        self.procs[job['id']] = p
        result = error = None
        with open(job['log'], 'w', encoding='utf-8') as log:
            for line in p.stdout:
                log.write(line); log.flush()
                if line.startswith('@progress '):
                    job['progress'] = json.loads(line[10:])
                    self.broadcast({'type': 'progress', 'id': job['id'], **job['progress']})
                elif line.startswith('@result '): result = json.loads(line[8:])
                elif line.startswith('@error '): error = line[7:].strip()
        p.wait(); self.procs.pop(job['id'], None)
        if p.returncode or result is None:
            job['state'] = 'cancelled' if p.returncode in (-9, -15) and error is None else 'failed'
            job['error'] = error or f'任务进程退出码 {p.returncode}，见日志 {job["log"]}'
            for f in job['_w'].get('outs', []):      # 导出没做完：删掉临时文件
                if os.path.exists(f): os.remove(f)
            return
        job['result'] = self._finish(job, result)
        job['state'] = 'done'

    def _finish(self, job, r):
        """任务跑完后改工程（测量记录、登记成片）也走 apply，来源记成发起任务的人。"""
        P = self.open(job['dir']); src = job['source']
        if job['type'] == 'measure':
            rel = os.path.relpath(r['report'], P.dir)
            i = job['args'].get('patch', 0)
            self.cmd(P.dir, 'measure_record', {'report': rel, 'patch': i}, src)
            if job['args'].get('auto_apply', True):
                r['applied'] = self.cmd(P.dir, 'measure_apply', {'patch': i, 'report': rel}, src)
        elif job['type'] == 'full':
            with self.plocks[P.dir]:
                v = P.data['计数']['成片'] + 1
                ext = os.path.splitext(r['out'])[1] or '.mp4'
                while os.path.exists(os.path.join(P.dir, '成片', naming.output_name(P.data['镜号'], v, ext))): v += 1   # 不覆盖软件外做的成片
                name = naming.output_name(P.data['镜号'], v, ext)
                dst = os.path.join(P.dir, '成片', name)
                os.replace(r['out'], dst)
                lg = r['out'].rsplit('.', 1)[0] + '_log.json'
                if os.path.exists(lg): os.replace(lg, dst.rsplit('.', 1)[0] + '_log.json')
            r['out'] = dst
            r['version'] = self.cmd(P.dir, 'version_add', {'file': f'成片/{name}', 'job': job['id'], 'V': v}, src)
            if r.get('质检'):
                with open(dst.rsplit('.', 1)[0] + '_质检.json', 'w', encoding='utf-8') as f: json.dump(r['质检'], f, ensure_ascii=False, indent=1)
        elif job['type'] == 'pack':
            r['应用'] = self.cmd(P.dir, 'pack_apply', {'moves': r['拷了']}, src) if r['拷了'] else {'拷进来': 0}
        elif job['type'] == 'preview':      # 预览不进工程文件（撤销不该把它撤回去）：记在 缓存/预览/预览.json，旧的预览删掉
            pdir = os.path.dirname(r['out'])
            rec = {'文件': os.path.relpath(r['out'], P.dir), '任务': job['id'], '指纹': job['_w']['指纹'], '时间': _stamp(),
                   '帧数': r.get('frames'), '用时': r.get('用时'), '来源': src}
            with open(os.path.join(pdir, '预览.json'), 'w', encoding='utf-8') as f: json.dump(rec, f, ensure_ascii=False, indent=1)
            for g in glob.glob(os.path.join(pdir, '预览_*')):
                if not os.path.basename(g).startswith(f'预览_{job["id"]}'): os.remove(g)
            r = {'预览': rec}
            self.broadcast({'type': 'preview', 'dir': P.dir})
        elif job['type'] == 'qc':
            stem = r['视频'].rsplit('.', 1)[0]
            if r.get('质检'):
                with open(stem + '_质检.json', 'w', encoding='utf-8') as f: json.dump(r['质检'], f, ensure_ascii=False, indent=1)
            if r.get('审片'):
                with open(stem + '_审片.json', 'w', encoding='utf-8') as f: json.dump(r['审片'], f, ensure_ascii=False, indent=1)
        elif job['type'] == 'solve':
            r['应用'] = self.cmd(P.dir, 'solve_apply', {'patch': job['_w']['补丁'], 'geometry': r['几何'], 'params': r['参数'],
                                                       'report': r['报告']}, src)
        elif job['type'] == 'auto':
            r['应用'] = self.cmd(P.dir, 'auto_apply', {'patch': job['_w']['补丁'], 'params': r['参数'], 'report': r['报告']}, src)
        elif job['type'] == 'asset' and job['_w'].get('种类') == '参考片':
            w = job['_w']
            r['应用'] = self.cmd(P.dir, 'asset_add', {'name': w['名字'], 'file': r['文件'], 'crop': w['裁切'], 'kind': '参考片',
                                                       'ref': {'来源': w['文件'], '缩放': r['缩放'], '解码': w['解码'], '缩放比较': r['缩放比较']},
                                                       'gen': {'任务': job['id']}}, src)
        elif job['type'] == 'asset' and job['_w'].get('种类') == '抠像':
            w = job['_w']
            r['应用'] = self.cmd(P.dir, 'asset_add', {'name': w['名字'], 'file': r['文件'], 'crop': [0, 0, w['宽'], w['高']], 'kind': '抠像',
                                                       'ref': {'幕色': r['幕色'], '低阈': w['低阈'], '高阈': w['高阈'], '预模糊': w['预模糊'],
                                                               '实心遮罩': bool(w['实心遮罩'])},
                                                       'gen': {'方法': r.get('方法') or '内置多色发丝抠像', '任务': job['id'],
                                                               '证据图': os.path.relpath(r['证据图'], P.dir), '报告': r['报告']}}, src)
        elif job['type'] == 'asset' and job['_w'].get('种类') == '替换区反推':
            w = job['_w']
            r['应用'] = self.cmd(P.dir, 'asset_add', {'name': w['名字'], 'file': r['文件'], 'crop': w['裁切'], 'objects': ['替换区'],
                                                       'gen': {'方法': '替换区反推', '排除': w['排除'], '间隔': w['间隔'], '窗口': w['窗口'],
                                                               '门槛': w['门槛'], '任务': job['id']}}, src)
        elif job['type'] == 'asset':
            w = job['_w']
            gen = {'方法': f'SAM 2.1 {w.get("模型名", "大")}模型', '画面': w['画面'], '提示': w['原提示'], '第二遍帧': w['第二遍帧'], '任务': job['id'],
                   '第一遍': os.path.relpath(r['第一遍'], P.dir), '证据图': os.path.relpath(r['证据图'], P.dir), '报告': r['报告']}
            r['应用'] = self.cmd(P.dir, 'asset_add', {'name': w['名字'], 'file': r['文件'], 'crop': w['裁切'], 'objects': w['对象'],
                                                       'picture': w['画面'], 'gen': gen}, src)
        elif job['type'] == 'region_track':
            w = job['_w']
            info = {'任务': job['id'], '可疑': r['可疑'], '模型': w.get('模型名', '中'), '用时': r.get('用时'), '笔数': w['笔数'],
                    '证据图': os.path.relpath(r['证据图'], P.dir), '报告': r['报告']}
            r = {'应用': self.cmd(P.dir, 'region_track_apply', {'patch': w['补丁'], 'item': w['跟踪项'], 'file': r['文件'], 'crop': w['裁切'], 'info': info}, src),
                 '可疑': r['可疑']}
            self.broadcast({'type': 'preview_stale', 'dir': P.dir})
        elif job['type'] == 'hand':
            w = job['_w']
            info = {'任务': job['id'], '指纹': w['指纹'], '可疑': r['可疑'], '范围框': r['范围框'], '帧数': r['帧数'],
                    '模型': w.get('模型名', '大'), '用时': r.get('用时'),
                    '面积中位': r['报告']['遮罩']['面积中位'], '提示帧': [p['帧'] for p in w['原提示']],
                    '证据图': os.path.relpath(r['证据图'], P.dir), '报告': r['报告']}
            r = {'应用': self.cmd(P.dir, 'hand_track_apply', {'block': w['颜色块'], 'file': r['文件'], 'crop': w['裁切'], 'info': info}, src),
                 '可疑': r['可疑'], '证据图': r['证据图'], '报告': r['报告']}
        elif job['type'] in ('face', 'face_render'):
            w = job['_w']
            if job['type'] == 'face':
                info = {'任务': job['id'], '检测用时': r['检测用时'], '帧数': r['帧数'], '有脸帧': r['有脸帧']}
                r['应用'] = self.cmd(P.dir, 'face_apply', {'file': r['检测文件'], 'info': info, 'box': w.get('box')}, src)
            out = r.get('出片') if job['type'] == 'face' else r
            if out:
                with self.plocks[P.dir]:
                    no = naming.next_face_no(os.path.join(P.dir, '导出'), P.data['镜号'])
                    dst = os.path.join(P.dir, '导出', naming.face_name(P.data['镜号'], no))
                    os.replace(out['out'], dst)
                out['out'] = dst
        elif job['type'] == 'track':
            r = {'应用': self.cmd(P.dir, 'track_apply', {'block': job['args']['block'], 'keys': r['关键帧'], 'info': r['跟踪']}, src),
                 '跟踪': r['跟踪']}
        elif job['type'] == 'upscale_blur_track':
            ap = self.cmd(P.dir, 'upscale_blur_track_apply', {
                'file': r['文件'], 'crop': r['裁切'], 'frames_n': r['帧数'],
                'method': r['方法'], 'fingerprint': r['指纹'],
                'prompt_frames': r.get('提示帧'), 'elapsed': r.get('用时'),
            }, src)
            r = {'应用': ap, '方法': r['方法'], '用时': r.get('用时'), '提示帧': r.get('提示帧')}
        elif job['type'] == 'upscale':
            w = job['_w']
            rt = w['设置']['路线']
            with self.plocks[P.dir]:
                no = P.data['计数'].get('提升画质', 0) + 1
                while any(os.path.exists(P.path(f'提升画质/{naming.upscale_name(P.data["镜号"], no, k, route=r0)}'))
                          for r0 in ('人头模糊', '全帧深度', '原片')
                          for k in ([None] if len(r['段']) == 1 else range(1, len(r['段']) + 1))): no += 1
                multi = len(r['段']) > 1
                files = [f'提升画质/{naming.upscale_name(P.data["镜号"], no, k + 1 if multi else None, route=rt)}' for k in range(len(r['段']))]
                for sg, f in zip(r['段'], files): os.replace(sg['文件'], P.path(f))
                stem = P.path(f'提升画质/{naming.upscale_name(P.data["镜号"], no, None, "", route=rt)}')
                os.replace(r['验收图'], stem + '_6帧验收.jpg')
                with open(stem + '_报告.json', 'w', encoding='utf-8') as fh: json.dump(r['报告'], fh, ensure_ascii=False, indent=1)
            rec = {'编号': no, '时间': _stamp(), '来源': src, '工程版本': job['rev'], '任务': job['id'], '路线': rt,
                   '范围': [w['派生']['入点'], w['派生']['出点']], '设置': w['设置'], '派生': w['派生'], '文件': files,
                   '验收图': os.path.relpath(stem + '_6帧验收.jpg', P.dir), '报告': os.path.relpath(stem + '_报告.json', P.dir)}
            self.cmd(P.dir, 'upscale_record', {'record': rec}, src)
            r = {'编号': no, '文件': [P.path(f) for f in files], '验收图': stem + '_6帧验收.jpg', '报告': r['报告']}
        elif job['type'] == 'export':
            a = job['_w']['args']
            with self.plocks[P.dir]:
                no = P.data['计数']['导出'] + 1
                multi = len(r['段']) > 1
                files = [f'导出/{naming.export_name(P.data["镜号"], no, k + 1 if multi else None)}' for k in range(len(r['段']))]
                for s, f in zip(r['段'], files):
                    if os.path.exists(P.path(f)): raise ProjectError(f'导出文件已存在：{P.path(f)}')
                for s, f in zip(r['段'], files): os.replace(s['文件'], P.path(f))
            rec = export.make_record(a, r, no, files, src, job['rev'], _stamp())
            r = {'导出': self.cmd(P.dir, 'export_record', {'record': rec}, src), '文件': [P.path(f) for f in files],
                 '段': rec['段'], '警告': rec['警告']}
        return r


# ---------- HTTP ----------
E = None
SERVER_TOKEN = None


class LocalOnly:
    """只接受本机授权程序的请求（HTTP 和 WebSocket 都管）。
    1. 校验 Host、Sec-Fetch-Site 与 Origin（按 RFC 3986 解析主机名，防 DNS 重绑定、跨站探测与 userinfo@ 绕过）；
    2. 守护进程启动后启用 X-Xiufu-Token 会话令牌鉴权（单元测试直接用 TestClient 时 SERVER_TOKEN 为 None）。"""
    HOSTS = {'127.0.0.1', 'localhost', 'testserver'}  # testserver 是 TestClient 的默认 Host

    def __init__(self, inner):
        self.inner = inner

    @classmethod
    def _deny_reason(cls, h, path='', method='GET'):
        host = h.get('host', '').rsplit(':', 1)[0]
        hosts = cls.HOSTS if SERVER_TOKEN is None else cls.HOSTS - {'testserver'}     # testserver 只给单元测试，真引擎不认
        if host not in hosts or h.get('sec-fetch-site') == 'cross-site':
            return 'local only'
        origin = h.get('origin', '')
        if origin:
            oh = urllib.parse.urlsplit(origin).hostname or ''
            if oh not in hosts:
                return 'local only'
        if SERVER_TOKEN is not None and not hmac.compare_digest(h.get('x-xiufu-token', ''), SERVER_TOKEN):
            # 网页界面：网页文件和登录页不用口令；其余要带同源的登录凭证（见 webui.py）
            if webui.public(path, method) or webui.cookie_ok(h, STATE_DIR): return None
            return 'forbidden'
        return None

    async def __call__(self, scope, receive, send):
        if scope['type'] in ('http', 'websocket'):
            h = {k.decode('latin-1').lower(): v.decode('latin-1') for k, v in scope['headers']}
            reason = self._deny_reason(h, scope.get('path', ''), scope.get('method', 'GET'))
            if reason:
                if scope['type'] == 'websocket':
                    await send({'type': 'websocket.close', 'code': 1008})
                else:
                    await send({'type': 'http.response.start', 'status': 403,
                                'headers': [(b'content-type', b'text/plain')]})
                    await send({'type': 'http.response.body', 'body': reason.encode('ascii')})
                return
            if scope['type'] == 'http':
                src = h.get('x-xiufu-source', '').strip()
                path = scope.get('path', '')
                if src and src != 'Peter' and path not in ('/cmd', '/job'):
                    E.note_agent(src, path)
        await self.inner(scope, receive, send)

app = FastAPI(title='视频修复工具 引擎', version=__version__)
app.add_middleware(LocalOnly)


def _err(e):
    code = 409 if isinstance(e, ConflictError) else 423 if isinstance(e, LockedError) else 400
    return HTTPException(code, str(e))


def _guard(fn, *a, **k):
    try:
        return fn(*a, **k)
    except (ProjectError, KeyError, IndexError, ValueError, TypeError, FileNotFoundError) as e:
        raise _err(e if isinstance(e, ProjectError) else ProjectError(f'{type(e).__name__}: {e}'))


@app.get('/health')
def health():
    return {'app': '视频修复工具', 'version': __version__, 'api': API, 'code_hash': CODE_HASH,
            'pid': os.getpid(), 'python': sys.executable,
            'projects': list(E.projects), 'jobs_running': [j['id'] for j in E.jobs.values() if j['state'] == 'running'],
            'agents': E.agents, 'ffmpeg': ffmpeg_status()}


@app.get('/tools/ffmpeg')
def tools_ffmpeg(refresh: bool = False):
    """ffmpeg 找不找得到、有没有 libx265（Mac 程序启动时查；替用户装完后 refresh=1 重查）。"""
    return ffmpeg_status(refresh)


@app.post('/project/create')
def project_create(b: dict = Body(...)):
    return _guard(lambda: E.adopt(Project.create(b['dir'], b['original'], b.get('shot'), b.get('audio'),
                                                 b.get('source', 'Peter'))).status())


@app.post('/project/import_settings')
def project_import_settings(b: dict = Body(...)):
    return _guard(lambda: E.adopt(import_settings(b['settings'], b['dir'], b.get('source', 'Peter'),
                                                  allow_exec=bool(b.get('allow_exec', False)))).status())


@app.get('/project/pack_plan')
def project_pack_plan(dir: str):
    """打包交接预检清单：列出将从工程目录外拷入工程的源文件路径与目标位置。"""
    return _guard(lambda: {'计划': E.open(dir).pack_plan()})


@app.get('/project/status')
def project_status(dir: str):
    return _guard(lambda: E.open(dir).status())


@app.get('/project/get')
def project_get(dir: str, path: str = ''):
    return _guard(lambda: {'版本': E.open(dir).rev, 'value': E.open(dir).get(path or None)})


@app.get('/project/history')
def project_history(dir: str, n: int = 20):
    return _guard(lambda: E.open(dir).history(n))


@app.get('/project/proxy')
def project_proxy(dir: str):
    return _guard(lambda: proxy.status(E.open(dir)))


@app.get('/project/samples')
def project_samples(dir: str):
    """最新一批样张（界面叠「成片样张 / 差分」层用）：目录、有哪几帧、渲的时候工程版本、工作区、合成设置后来改没改。还没渲过返回 null。"""
    def f():
        P = E.open(dir)
        ds = [d for d in glob.glob(os.path.join(P.dir, '样张', '*')) if os.path.exists(os.path.join(d, 'meta.json'))]
        if not ds: return None
        d = max(ds, key=os.path.getmtime)
        with open(os.path.join(d, 'meta.json'), encoding='utf-8') as fh: m = json.load(fh)
        fr = sorted(int(x.group(1)) for x in (re.match(r'f(\d+)_out\.png$', os.path.basename(p))
                                              for p in glob.glob(os.path.join(d, 'f*_out.png'))) if x)
        try: same = m.get('cfg') == cfg_hash(P.compose_cfg())
        except ProjectError: same = False
        return {'目录': d, '帧': fr, '工程版本': m.get('rev'), '工作区': m.get('work'), '设置没变': same}
    return _guard(f)


@app.get('/help')
def help_():
    return help_doc()


@app.get('/ops/kinds')
def ops_kinds(dir: str = ''):
    """能用的工序（自带的 + 这个工程 工序/ 下的试验工序）和各自的参数说明；还有 SAM 2 环境在不在。"""
    return _guard(lambda: {'工序': ops.describe(E.open(dir).dir if dir else None), '遮罩跟踪': sam.status()})


@app.post('/ops/trust')
def ops_trust(b: dict = Body(...)):
    """人工核查后确认信任试验工序当前的脚本 sha256（存本机 trusted_ops.json，代码一旦变动自动失效）。"""
    def f():
        P = E.open(b['dir'])
        sha = (b.get('sha256') or '').strip()
        if len(sha) != 64:
            raise ProjectError('确认信任必须传入完整的 64 位脚本 sha256')
        try:
            fp = ops.code_file(b['kind'], P.dir)
            if not fp: raise ProjectError(f'不是试验工序：{b["kind"]}')
            r = ops.trust_file(fp, sha, b.get('source', 'Peter'))
        except ops.OpError as e:
            raise ProjectError(str(e))
        E.broadcast({'type': 'project', 'dir': P.dir, 'rev': P.rev, 'cmd': 'op_trust', 'source': b.get('source', 'Peter')})
        return r
    return _guard(f)


@app.get('/export/plan')
def export_plan(dir: str, box: int, platform: str, in_frame: int | None = None, out_frame: int | None = None,
                max_sec: float | None = None, cuts: str = ''):
    def f():
        try: return export.plan(E.open(dir), box, platform, in_frame, out_frame, max_sec=max_sec, cuts=cuts or None)
        except (export.ExportError, ValueError) as e: raise ProjectError(str(e))
    return _guard(f)


@app.get('/upscale/plan')
def upscale_plan(dir: str, params: str = ''):
    """提升画质：不跑，看设置、实际 σ、分段和平台时长、深度环境。params = JSON（盖过工程里存的设置）。"""
    def f():
        try: return upscale.plan(E.open(dir), json.loads(params) if params else {})
        except (upscale.UpscaleError, ValueError) as e: raise ProjectError(str(e))
    return _guard(f)


@app.get('/upscale/get')
def upscale_get(dir: str):
    """提升画质：工程里存的设置、出过的记录、最新一条的报告。"""
    def f():
        P = E.open(dir); d = P.data
        recs = d.get('提升画质记录') or []
        last = None
        if recs and os.path.exists(P.path(recs[-1]['报告'])):
            with open(P.path(recs[-1]['报告']), encoding='utf-8') as fh: last = json.load(fh)
        return {'设置': (d.get('提升画质') or {}).get('设置') or {}, '默认': upscale.DEFAULTS,
                '记录': [{k: r.get(k) for k in ('编号', '时间', '来源', '路线', '范围', '文件', '验收图', '报告', '派生')} for r in recs],
                '最新报告': last}
    return _guard(f)


@app.get('/platforms')
def platform_specs():
    return {'平台': platforms.table()}


@app.get('/depth/status')
def depth_status():
    return depth.status()


@app.get('/facedet/status')
def facedet_status():
    """找脸用什么：Mac 是系统自带 Vision（不用装）；Windows 是 MediaPipe 环境（xiufu face-env setup）。"""
    if not face.use_mediapipe(): return {'可用': True, '检测器': 'macOS Vision', '问题': None}
    from . import facedet
    return {**facedet.status(), '检测器': 'MediaPipe'}


@app.get('/keying/status')
def keying_status():
    return keying.status()


@app.get('/keying/pick')
def keying_pick(dir: str, n: int, x: float, y: float):
    """画面吸管取色：在原片第 n 帧 (x, y) 处取 9×9 邻域中位数背景幕色（BT.709 0–1 RGB）。"""
    def f():
        keying.require()
        P = E.open(dir); o = P.data['原片']
        return keying.pick_screen_color(o['文件'], o['宽'], o['高'], n, x, y)
    return _guard(f)


@app.get('/keying/preview')
def keying_preview(dir: str, n: int, screen: str = '自动', low: float = 0.05, high: float = 0.96,
                   spill: float = 1.0, despill: float = 0.97, max_side: int = 800):
    """单帧实时棋盘格抠像预览（<0.15s，免跑完整视频）：方便调绿幕/蓝幕/吸管颜色与阈值。"""
    def f():
        import cv2, numpy as np
        from .compose import frames
        keying.require()
        P = E.open(dir); o = P.data['原片']
        W, H = o['宽'], o['高']
        im = next(frames(o['文件'], W, H, start=max(0, min(int(n), o['帧数'] - 1)), count=1), None)
        if im is None: raise ProjectError(f'读不到第 {n} 帧')
        if max(W, H) > max_side:
            s = max_side / max(W, H)
            im = cv2.resize(im, (max(2, int(round(W * s))), max(2, int(round(H * s)))), interpolation=cv2.INTER_AREA)
        if screen in ('自动', '自动绿幕', '自动蓝幕'):
            bg = keying.auto_screen_from_samples([im], screen)
        else:
            bg = keying._norm_bg_param([float(v) for v in screen.split(',')])
        fg, al = keying.builtin_key_frame(im, bg, low=low, high=high, spill=spill)
        fg, al = keying.finish_frame(fg, al, {'边缘仿色': despill})
        h, w = al.shape
        yy, xx = np.mgrid[:h, :w]
        chk = np.where(((yy // 20 + xx // 20) % 2)[..., None] == 0, 0.22, 0.38).astype(np.float32)
        comp = fg * al[..., None] + chk * (1.0 - al[..., None])
        ok, b = cv2.imencode('.png', (np.clip(comp, 0, 1)[..., ::-1] * 255 + 0.5).astype(np.uint8))
        return Response(b.tobytes(), media_type='image/png',
                        headers={'X-Screen': ','.join(f'{v:.4f}' for v in bg)})
    return _guard(f)


@app.get('/mcp/ping')
def mcp_ping(action: str = ''):
    """MCP 子进程启动握手与保活心跳：让左下角实时显示当前在线并正在使用本工具的智能体。"""
    return {'ok': True, 'agents': E.agents}


@app.get('/connect/plan')
def connect_plan(entry: str = ''):
    from . import connect as conn
    p = conn.plan(entry or conn.ENTRY)
    now = time.time()
    p['在线智能体'] = {k: {**v, '活跃': (now - v.get('时间戳', 0)) < 120} for k, v in E.agents.items()}
    return p


@app.post('/connect/apply')
def connect_apply(b: dict = Body(...)):
    from . import connect as conn
    def f():
        try:
            r = conn.apply(b.get('target', 'all'), b.get('entry') or conn.ENTRY)
        except RuntimeError as e:
            raise ProjectError(str(e))
        E.broadcast({'type': 'connect_changed'})
        return {'结果': r, '计划': conn.plan(b.get('entry') or conn.ENTRY)}
    return _guard(f)


@app.post('/cmd')
def cmd(b: dict = Body(...)):
    return _guard(E.cmd, b['dir'], b['cmd'], b.get('args') or {}, b.get('source', 'Peter'), b.get('base_rev'))


@app.post('/job')
def job_submit(b: dict = Body(...)):
    return _guard(E.submit, b['dir'], b['type'], b.get('args') or {}, b.get('source', 'Peter'))


@app.get('/job/{jid}')
def job_get(jid: str):
    return _guard(lambda: E.job_view(E.jobs[jid]))


@app.get('/job/{jid}/wait')
def job_wait(jid: str, timeout: float = 60):
    return _guard(E.wait, jid, min(timeout, 1800))


@app.post('/job/{jid}/cancel')
def job_cancel(jid: str):
    return _guard(E.cancel, jid)


@app.get('/jobs')
def jobs(dir: str = ''):
    return [E.job_view(j) for j in E.jobs.values() if not dir or j['dir'] == os.path.abspath(dir)]


@app.get('/frame')
def frame(dir: str, layer: str, n: int, roi: str = '', max_side: int = 1600, patch: int = 0, seg: int = 0, op: int = 0, name: str = ''):
    r = [int(v) for v in roi.split(',')] if roi else None
    return Response(_guard(frame_png, E.open(dir), layer, n, r, max_side, patch, seg, op, name), media_type='image/png')


def region_track_args(P, patch, item, jid):
    """「跟着人动」跟踪：工作区当裁切，这一项的笔画画成提示遮罩（handmask 那一套：双向、提示帧用画的形状）。"""
    import cv2, numpy as np
    from . import handmask as hm
    p = P.data['补丁'][patch]
    it = next((t for t in p.get('替换区跟踪') or [] if t['编号'] == item), None)
    if it is None: raise ProjectError(f'补丁 {patch} 没有跟踪项 {item}')
    crop = P.work_area()
    m = hm.draw(np.zeros((crop[3], crop[2]), np.uint8), [{**st, '擦': False} for st in it['笔画']], crop)
    if not m.any(): raise ProjectError('这一项的笔画都画在工作区外面了')
    out = os.path.join(P.dir, '缓存', '素材', f'替换区{p["编号"]}_{item}'); os.makedirs(out, exist_ok=True)
    f = os.path.join(out, f'提示_{jid}.png'); plat.imwrite(f, m)
    a = sam.job_args(P, f'替换区{p["编号"]}_{item}', {'画面': '原片', '裁切': crop, '对象': ['遮罩'], '提示': [{'对象': 0, '帧': it['帧'], '遮罩文件': f}],
                                                  '第二遍': None, '双向': True, '模型': it.get('模型') or '中'}, jid)
    a.update({'补丁': patch, '跟踪项': item, '笔数': len(it['笔画'])})
    return a


def preview_info(P):
    """最新一条预览和审核：设置没变 = 是按现在的合成设置出的 / 看的（合成设置的指纹对得上）。"""
    try: fp = cfg_hash(P.compose_cfg())
    except ProjectError: fp = None
    f = os.path.join(P.dir, '缓存', '预览', '预览.json')
    pv = None
    if os.path.exists(f):
        with open(f, encoding='utf-8') as fh: pv = json.load(fh)
        pv['存在'] = os.path.exists(P.path(pv['文件'])); pv['文件'] = P.path(pv['文件']); pv['设置没变'] = fp is not None and pv['指纹'] == fp
    rv = P.data.get('审核')
    if rv: rv = {**rv, '设置没变': fp is not None and rv.get('指纹') == fp}
    return {'预览': pv, '审核': rv, '指纹': fp}


@app.get('/project/preview')
def project_preview(dir: str):
    """预览和审核的状态（界面「预览」层、出成片前的提醒用）。"""
    return _guard(lambda: preview_info(E.open(dir)))


_outline_cache = {}
_instant_cache, _instant_lock = {}, threading.Lock()


@app.get('/frame/compose')
def frame_compose(dir: str, n: int, raw: int = 0, ops: int = 1):
    """第 n 帧按现在的设置合成好的样子（界面画完替换区马上看这一帧；raw=1 = 不调色、不调清晰度、不做工序，看处理前；ops=1 含已信任工序）：
    工作区大小的 PNG，位置在响应头 X-Rect（x,y,宽,高）。预扫过的任务按「去掉替换区修改的设置」缓存，第一次慢（增益+偏移要先看完全片），之后零点几秒。"""
    def f():
        import numpy as np, cv2
        from .compose import 任务
        P = E.open(dir)
        cfg = P.compose_cfg()
        if cfg['出片'].get('方式') in ('YUV增量', '透明'): raise ProjectError(f'出片方式「{cfg["出片"]["方式"]}」不出即时画面')
        run_ops = bool(ops and not raw and cfg.get('工序') and not P.untrusted_ops())
        if not run_ops: cfg.pop('工序', None)
        base = {**cfg, '补丁': [{k: v for k, v in p.items() if k not in ('替换区修改', '替换区跟踪')} for p in cfg['补丁']]}
        key = (P.dir, cfg_hash(base))
        with _instant_lock:
            T = _instant_cache.get(key)
            if T is None:
                for k in [k for k in _instant_cache if k[0] == P.dir]: del _instant_cache[k]
                T = 任务(base, say=lambda s: None); T.prepare()
                _instant_cache[key] = T
            for Q, pc in zip(T.patches, cfg['补丁']): Q.set_edits(pc.get('替换区修改'), pc.get('替换区跟踪'), T.xs, T.ys)
            im = T.compose_one(int(n), bool(raw), with_ops=run_ops)
        ok, b = cv2.imencode('.png', (np.clip(im, 0, 1)[..., ::-1] * 255 + 0.5).astype(np.uint8))
        return Response(b.tobytes(), media_type='image/png', headers={'X-Rect': ','.join(map(str, T.ws)), 'X-Ops': '1' if run_ops else '0'})
    return _guard(f)


@app.get('/region/outline')
def region_outline(dir: str, patch: int, n: int):
    """补丁 patch 第 n 帧的替换区轮廓（用笔刷改过的替换区，界面画边线用）：内 = 替换区边，外 = 羽化带外沿；原片坐标的折线。"""
    def f():
        import cv2, numpy as np
        from .compose import 补丁, color_of
        P = E.open(dir)
        cfg = P.compose_cfg()
        live = [i for i, p in enumerate(P.data['补丁']) if not p.get('停用')]
        if patch not in live: raise ProjectError(f'补丁 {patch} 停用了或不存在')
        pc = cfg['补丁'][live.index(patch)]
        key = (P.dir, patch, cfg_hash({'补丁': pc, '工作区': cfg['工作区']}))
        if key not in _outline_cache:
            if len(_outline_cache) > 8: _outline_cache.clear()
            X0, Y0, W, H = cfg['工作区']; off = cfg.get('像素中心', 0.5)
            _outline_cache[key] = 补丁(pc, cfg['工作区'], np.arange(W) + X0 + off, np.arange(H) + Y0 + off, color_of(cfg['原片'])['矩阵'])
        Q = _outline_cache[key]; X0, Y0 = cfg['工作区'][:2]
        a = Q.alpha_at(int(n))[..., 0]

        def lines(m):
            cs, _ = cv2.findContours(m.astype(np.uint8), cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)
            return [[[int(x) + X0, int(y) + Y0] for x, y in cv2.approxPolyDP(c, 0.8, True)[:, 0]] for c in cs if len(c) >= 3]
        return {'内': lines(a > 0.98), '外': lines(a > 0.02), '段': [[g[0], g[1]] for g in Q.groups]}
    return _guard(f)


@app.get('/face/paths')
def face_paths(dir: str):
    """人脸涂绿：每个人的设置和 lo–hi 每帧的椭圆 [cx, cy, a, b]（原片像素，中心已上移；不涂的人也给，界面画虚线）。"""
    def f():
        P = E.open(dir)
        if not P.data.get('人脸'): return {'人': [], '路径': []}
        m = P.face_model()
        return {'人': m.summary(), '路径': m.paths(), '版本': P.rev}
    return _guard(f)


@app.get('/upscale/blur_mask')
def upscale_blur_mask(dir: str, n: int):
    """转深度手涂模糊区第 n 帧的跟踪遮罩（8 位灰度 PNG + X-Crop 头，供界面实时预览逐帧跟着动的青色选区）。"""
    def f():
        png, crop = upscale.blur_mask_png(E.open(dir), n)
        return Response(png, media_type='image/png', headers={'X-Crop': ','.join(map(str, crop))})
    return _guard(f)


@app.get('/block/mask')
def block_mask(dir: str, block: int, n: int):
    """颜色块（按遮罩涂 / 手画遮罩）第 n 帧涂色的透明度：裁切大小的灰度 PNG（255 = 涂满），裁切在响应头 X-Crop（x,y,宽,高）。
    界面按帧取来画真实形状；手画的提示帧改过还没重跟时给新画的形状。"""
    def f():
        png, crop = block_alpha_png(E.open(dir), block, n)
        return Response(png, media_type='image/png', headers={'X-Crop': ','.join(map(str, crop))})
    return _guard(f)


@app.get('/qc/get')
def qc_get(dir: str, run: str, part: str = '总览', frames: str = '', region: str = ''):
    P = E.open(dir)
    return _guard(review.get, P.dir, run, part, [int(x) for x in frames.split(',') if x] or None, region)


@app.get('/frame/luma')
def frame_luma(dir: str, frames: str):
    return _guard(luma_blocks, E.open(dir), [int(x) for x in frames.split(',') if x])


# ---------- 网页界面（webui.py） ----------

@app.get('/ui')
def ui_root():
    return RedirectResponse('/ui/', status_code=307)


@app.get('/ui/{rel:path}')
def ui_static(rel: str, request: Request):
    p = webui.static_path(rel)
    if not p: raise HTTPException(404, '没有这个文件')
    return FileResponse(p, media_type=webui.media_type(p), headers={
        'Cache-Control': 'no-cache', 'X-Content-Type-Options': 'nosniff', 'Referrer-Policy': 'no-referrer',
        'Content-Security-Policy': webui.CSP.format(host=request.headers.get('host', '127.0.0.1'))})


@app.post('/web/ticket')
def web_ticket():
    """启动器（带口令）要一个一次性进门码，30 秒内用 /web/login?code= 打开网页。"""
    return {'code': webui.new_ticket(), '有效秒数': webui.TICKET_SEC}


@app.get('/web/login')
def web_login(code: str, request: Request):
    if not webui.use_ticket(code): raise HTTPException(403, '进门码不对或过期了：请从图标重新打开')
    r = RedirectResponse('/ui/', status_code=303)
    r.set_cookie(webui.cookie_name(request.headers.get('host', '')), webui.secret(STATE_DIR),
                 httponly=True, samesite='strict', path='/')
    r.headers['Cache-Control'] = 'no-store'; r.headers['Referrer-Policy'] = 'no-referrer'
    return r


@app.get('/web/file')
def web_file(dir: str, path: str):
    """工程文件夹里的文件（视频支持拖动定位）。工程外的一律不给。"""
    def f():
        P = E.open(dir)
        p = webui.inside(P.dir, path)
        if not p or not os.path.isfile(p): raise ProjectError('只能取工程文件夹里的文件')
        return p
    p = _guard(f)
    return FileResponse(p, media_type=webui.media_type(p), headers={'Cache-Control': 'no-cache'})


@app.get('/web/media')
def web_media(dir: str, what: str = '代理'):
    """网页播放用的视频现在有没有：代理（proxy 任务 web=true 做）/ 预览（web 任务做）。"""
    def f():
        P = E.open(dir)
        if what == '代理': st = proxy.status(P, web=True)
        else:
            pv = preview_info(P)['预览']
            st = webui.preview_web_status(P, pv and pv['存在'] and pv['文件'])
        if st.get('文件'): st['文件'] = os.path.relpath(st['文件'], P.dir)
        return st
    return _guard(f)


@app.post('/web/pick')
def web_pick(b: dict = Body(...)):
    kind = b.get('kind', 'video')
    try: r = webui.pick(kind, b.get('start') or '')
    except (ValueError, RuntimeError) as e: raise HTTPException(400, str(e))
    if kind == 'folder': webui.remember_picked(r)
    return {'路径': r}


@app.post('/web/locate')
def web_locate(b: dict = Body(...)):
    """拖进来的原片在电脑上哪（网页拿不到路径）：按文件名 + 大小在常用文件夹里找。"""
    try: return {'路径': webui.locate(b['name'], int(b['size']), b.get('mtime'), [x for x in (b.get('near') or []) if isinstance(x, str)][:30])}
    except (KeyError, ValueError, TypeError) as e: raise HTTPException(400, str(e))


@app.post('/web/upload')
async def web_upload(request: Request, kind: str, name: str, dir: str):
    """拖进来的文件内容存进工程（补丁、音频）或刚选的文件夹（原片）。"""
    def dest():
        if kind == 'original': return webui.upload_dest(kind, dir, name)
        return webui.upload_dest(kind, E.open(dir).dir, name)
    p = _guard(dest)
    want = int(request.headers.get('content-length') or 0)
    if want and want > shutil.disk_usage(os.path.dirname(p)).free - (1 << 30):
        raise HTTPException(400, '磁盘空间不够放这个文件')
    tmp, got = p + '.part', 0
    try:
        with open(tmp, 'wb') as f:
            async for chunk in request.stream():
                f.write(chunk); got += len(chunk)
        if want and got != want: raise HTTPException(400, '文件没传完整')
        os.replace(tmp, p)
    except BaseException:
        try: os.remove(tmp)
        except OSError: pass
        raise
    return {'路径': p, '大小': got}


@app.post('/web/dropclean')
def web_dropclean(b: dict = Body(...)):
    webui.drop_clean(_guard(E.open, b.get('dir', '')).dir)
    return {'ok': True}


@app.post('/web/reveal')
def web_reveal(b: dict = Body(...)):
    try: webui.open_file(b['path']) if b.get('open') else webui.reveal(b['path'])
    except (ValueError, KeyError, OSError) as e: raise HTTPException(400, str(e))
    return {'ok': True}


@app.websocket('/events')
async def events(ws: WebSocket):
    q = asyncio.Queue(); key = (asyncio.get_running_loop(), q)
    E.listeners.add(key)          # 先登记再接受连接：连上之后的改动一条都不会漏
    await ws.accept()

    async def pump():
        while True:
            await ws.send_json(await q.get())

    t = asyncio.create_task(pump())
    try:
        while True:               # 同时盯着连接：对方断开或引擎要停时马上结束（不然停引擎会一直等这个连接）
            await ws.receive_text()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        t.cancel()
        E.listeners.discard(key)


def _free_port(start):
    for p in range(start, start + 20):
        with socket.socket() as s:
            if s.connect_ex(('127.0.0.1', p)) != 0: return p
    raise RuntimeError('找不到空闲端口')


def main():
    global E, SERVER_TOKEN
    import uvicorn
    from . import plat
    from .client import cleanup_orphan_servers
    ap = argparse.ArgumentParser(); ap.add_argument('--port', type=int, default=47821)
    a = ap.parse_args()
    os.makedirs(STATE_DIR, mode=0o700, exist_ok=True)
    try: os.chmod(STATE_DIR, 0o700)
    except OSError: pass
    # 全局单实例锁：启动新后台前自动清掉任何残留的孤儿引擎进程，保证整台机器永远最多只有 1 个引擎持有工程 .lock
    cleanup_orphan_servers(keep_pids=(os.getpid(),))
    singleton_fd = open(os.path.join(STATE_DIR, 'server.lock'), 'a+')
    try:
        plat.lock(singleton_fd)
    except BlockingIOError:
        cleanup_orphan_servers(keep_pids=(os.getpid(),))
        plat.lock(singleton_fd, block=True)
    singleton_fd.seek(0); singleton_fd.truncate(); singleton_fd.write(str(os.getpid())); singleton_fd.flush()
    port = _free_port(a.port)
    SERVER_TOKEN = secrets.token_hex(32)
    E = Engine()
    tmp = STATE_FILE + '.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump({'port': port, 'pid': os.getpid(), 'version': __version__, 'api': API,
                   'token': SERVER_TOKEN, 'started': _stamp(), 'python': sys.executable}, f)
    os.replace(tmp, STATE_FILE)
    try:
        uvicorn.run(app, host='127.0.0.1', port=port, log_level='warning', timeout_graceful_shutdown=3)
    finally:
        for P in E.projects.values(): P.close()
        try:
            with open(STATE_FILE, encoding='utf-8') as f:
                same_pid = json.load(f).get('pid') == os.getpid()
            if same_pid: os.remove(STATE_FILE)
        except Exception:
            pass


if __name__ == '__main__':
    main()
