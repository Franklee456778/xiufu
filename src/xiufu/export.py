"""导出生成素材（方案 2.1）：导出框裁出 → 缩放到 1080×1920 / 1920×1080 → 颜色块涂实心 → H.265 10 位 + AAC 320k。

- 分段查平台规格表（platforms.py）：H3 一段导出整条；Flow 每段最多 10 秒、Seedance 2.5 每段最多 30 秒，下一段从上一段结束前 2 秒开始，最后一段照实导出
- 整个范围只解码一遍，同一帧同时送进它所在的每一段的编码器：Flow 重叠部分两段的画面完全同源
- 解码只裁导出框外扩一圈（按原片标的矩阵 tv range 解成 16 位 RGB，和合成同一套解码），缩小用面积平均、放大用三次插值
- 编码按原片的矩阵和标签（709 原片 = 709 四项；Flow 出的 601 原片标 601）：Flow 把素材的 YUV 码值原样搬回补丁，补丁再按原片的矩阵解
- 颜色块按关键帧算出每帧位置，像素中心落在块里的都涂成纯色（红 255,0,0 / 黑 / 绿 0,255,0），不外扩、不羽化
- 按遮罩涂的颜色块（0.5，maskpaint.py）：每帧按遮罩的形状涂（补洞、外扩、约 1 像素抗锯齿），档案里逐帧记外接框
- 手画遮罩（handmask.py）：跟踪过 = 按跟踪出来的遮罩涂（同上）；没跟踪 = 每帧涂画的形状
- 人脸涂绿（face.py）：每帧按要涂的人的椭圆涂（约 2 像素抗锯齿）
- 音频按帧精确截同一段（按采样点截），AAC 320k；原片没音轨就用工程里设的音频（从「音频起点」秒开始对原片第 0 帧）
- 跑完由引擎改成规范名 ZB_日期_镜号导出NN(_段).mp4，并把导出档案（M2 已知几何对齐要用）写进工程
"""
import hashlib, json, os, subprocess, time

import numpy as np, cv2

from . import boxes, platforms
from .compose import color_of, frames
from .media import audio_streams, video_start

MARGIN = 8      # 解码时导出框外扩的像素（裁切边上的色度插值和整幅不同，留一圈不用）


class ExportError(Exception): pass


def audio_source(d):
    """导出用哪条音频：工程设了音频文件就用它，否则用原片自己的音轨；都没有返回 None。
    基准 = 原片第 0 帧对应这个文件里的秒数（文件起点算 0）。"""
    if d.get('音频'):
        st = audio_streams(d['音频'])
        if not st: raise ExportError(f'工程设的音频文件里没有音轨：{d["音频"]}')
        return {'来源': '音频文件', '文件': d['音频'], '流': 0, '采样率': st[0]['采样率'], '起点': st[0]['起点'],
                '基准': float(d.get('音频起点') or 0.0)}
    orig = d['原片']['文件']
    st = audio_streams(orig)
    if st:
        return {'来源': '原片', '文件': orig, '流': 0, '采样率': st[0]['采样率'], '起点': st[0]['起点'],
                '基准': video_start(orig)}
    return None


def job_args(P, box, platform, in_frame=None, out_frame=None, bitrate=None, max_sec=None, cuts=None):
    """检查并整理出导出任务要的全部参数（交给 worker 的只有这些，不再读工程）。"""
    d = P.data
    b = P._box(d, box)
    try:
        platform = platforms.name_of(platform)
        ms = platforms.norm_max_sec(max_sec)
        cs = platforms.norm_cuts(cuts)
    except ValueError as e: raise ExportError(str(e))
    N = d['原片']['帧数']; fps = d['原片']['帧率']; F = boxes.fps_fraction(fps)
    a = in_frame if in_frame is not None else (b['入点'] if b['入点'] is not None else 0)
    last = out_frame if out_frame is not None else (b['出点'] if b['出点'] is not None else N - 1)
    if not (0 <= a <= last < N): raise ExportError(f'导出范围 {a}–{last} 不在原片 0–{N - 1} 里')
    segs = boxes.seg_plan(a, last + 1, fps, platform, max_sec=ms, cuts=cs)
    enc = dict(d.get('导出设置') or {})
    if bitrate: enc['码率'] = str(bitrate)
    warn = []
    au = audio_source(d)
    if au is None:
        warn.append('原片没有音轨，工程里也没设音频文件：导出的是无声视频（要带声音先 audio_set）')
    elif au['起点'] > au['基准'] + a / F + 0.001:
        warn.append(f'音频从 {au["起点"]:.3f} 秒才开始，比导出起点晚：开头一段会没声音')
    if not b['颜色块']: warn.append('这个导出框里没有颜色块')
    seg_audio = []
    for sa, sb in segs:
        if au is None: seg_audio.append(None); continue
        t0 = au['基准'] + float(sa / F); n = round(float((sb - sa) / F) * au['采样率'])
        seg_audio.append({'文件': au['文件'], '流': au['流'], '采样率': au['采样率'], '起': t0,
                          '起采样': round(t0 * au['采样率']), '采样数': n})
    masks = {}                        # 按遮罩涂的颜色块要的素材（绝对路径）
    for c in b['颜色块']:
        for r in (c.get('遮罩') or {}).get('引用', []):
            n_ = r.rsplit('#', 1)[0]
            a_ = next((x for x in d.get('素材') or [] if x['名字'] == n_), None)
            if a_ is None: raise ExportError(f'颜色块 {c["编号"]} 引用的素材「{n_}」不在了')
            masks[n_] = dict(a_, 文件=P.path(a_['文件']))
        if c.get('手画'):
            from . import handmask
            if not handmask.tracked(c): warn.append(f'颜色块 {c["编号"]}（手画遮罩）还没跟踪：每帧都涂画的那个形状，不跟着人动')
            elif handmask.stale(c): warn.append(f'颜色块 {c["编号"]}（手画遮罩）跟踪后又改过笔画：导出用的还是上次的跟踪结果，要用新的先重新跟踪')
    faces = None                      # 人脸涂绿的颜色块：每帧的椭圆
    if any(c.get('人脸') not in (None, False) for c in b['颜色块']):
        from . import face
        m = P.face_model(); faces = face.ells_table(m)
        off = [p['编号'] for p in m.people if not p['涂']]
        if not faces['椭圆']: warn.append('人脸涂绿：没有要涂的脸')
        if off: warn.append(f'人脸涂绿：第 {"、".join(map(str, off))} 个人不涂')
    return {'工程': P.dir, '原片': d['原片']['文件'], '宽': d['原片']['宽'], '高': d['原片']['高'], '帧率': fps, '遮罩素材': masks,
            '平台': platform, '单段秒数': ms, '切分点': cs, '导出框': box, '方向': b['方向'], '框': list(b['框']),
            '颜色块': [dict(c) for c in b['颜色块']], '段': segs, '段音频': seg_audio,
            '音频来源': None if au is None else {k: au[k] for k in ('来源', '文件', '基准')},
            '编码': enc, '警告': warn, **({'人脸椭圆': faces} if faces else {})}


def plan(P, box, platform, in_frame=None, out_frame=None, max_sec=None, cuts=None):
    """导出前看一眼：分几段、每段哪几帧、多长、放大倍数、警告（不导出）。"""
    a = job_args(P, box, platform, in_frame, out_frame, max_sec=max_sec, cuts=cuts)
    F = boxes.fps_fraction(a['帧率'])
    return {'平台': a['平台'], '单段秒数': a['单段秒数'], '切分点': a['切分点'], '默认秒数': platforms.SPECS[a['平台']]['最长'],
            '可选秒数': platforms.SPECS[a['平台']]['可选秒数'],
            '导出框': box, '方向': a['方向'], '框': a['框'],
            '输出尺寸': list(boxes.OUT[a['方向']]), '放大倍数': round(boxes.zoom_of(a['框'], a['方向']), 4),
            '段': [{'段': k + 1, '起帧': sa, '止帧': sb - 1, '帧数': sb - sa, '起秒': round(float(sa / F), 4),
                   '时长': round(float((sb - sa) / F), 4), '平台时长': platforms.platform_seconds(sb - sa, a['帧率'], a['平台'])}
                  for k, (sa, sb) in enumerate(a['段'])],
            '规格': platforms.spec_text(a['平台'], a['单段秒数'], a['切分点']), '音频': a['音频来源'], '编码': a['编码'], '警告': a['警告']}


def _encoder(out, size, fps, enc, au, col):
    """col = 原片的色彩（compose.color_of）：按原片的矩阵编、标原片的标签（709 原片 = 以前的 709 四项）。"""
    OW, OH = size; TAGS = col['标签']
    cmd = ['ffmpeg', '-y', '-v', 'error', '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-s', f'{OW}x{OH}', '-r', fps,
           *TAGS, '-color_range', 'pc', '-i', '-']
    if au: cmd += ['-i', au['文件']]
    cmd += ['-map', '0:v']
    if au:
        e = au['起采样'] + au['采样数']
        cmd += ['-map', f'1:a:{au["流"]}', '-af', f'atrim=start_sample={au["起采样"]}:end_sample={e},asetpts=PTS-STARTPTS',
                '-c:a', 'aac', '-b:a', enc.get('音频码率', '320k')]
    cmd += ['-vf', f'scale=in_range=pc:out_range=tv:out_color_matrix={col["矩阵"]}:flags=accurate_rnd+full_chroma_int,format=yuv420p10le,'
                   f'setparams={col["setparams"]}:range=tv',
            '-c:v', 'libx265', '-preset', enc.get('预设', 'medium'), '-b:v', enc.get('码率', '80M'),
            '-maxrate', enc.get('最大', '100M'), '-bufsize', enc.get('缓冲', '160M'),
            '-tag:v', 'hvc1', '-x265-params', 'log-level=error', *TAGS, '-color_range', 'tv',
            '-max_muxing_queue_size', '4096', '-movflags', '+faststart', out]
    return subprocess.Popen(cmd, stdin=subprocess.PIPE)


def _close(p, out):
    p.stdin.close()
    if p.wait(): raise ExportError(f'编码失败（ffmpeg 退出码 {p.returncode}）：{out}')


def sha256(path):
    h = hashlib.sha256()
    with open(path, 'rb') as f:
        for b in iter(lambda: f.read(1 << 22), b''): h.update(b)
    return h.hexdigest()


def count_frames(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-count_packets', '-select_streams', 'v:0', '-show_entries',
                          'stream=nb_read_packets', '-of', 'csv=p=0', path], capture_output=True, text=True).stdout.split()
    return int(out[0]) if out else -1


def painted_frames(a, paint=None, say=print):
    """逐帧 (原片帧号, 涂好颜色块的导出画面 float 0–1, {颜色块编号: 这一帧的透明度（按遮罩涂的才有）})。paint：逐帧涂色记录（追加）。"""
    from . import maskpaint
    W, H = a['宽'], a['高']; box = a['框']; orient = a['方向']
    OW, OH = boxes.OUT[orient]
    x, y, w, h = box
    X0, Y0 = max(0, (x - MARGIN) // 2 * 2), max(0, (y - MARGIN) // 2 * 2)
    X1, Y1 = min(W, -(-(x + w + MARGIN) // 2) * 2), min(H, -(-(y + h + MARGIN) // 2) * 2)
    interp = None if w == OW else cv2.INTER_AREA if w > OW else cv2.INTER_CUBIC
    segs = a['段']; A, B = segs[0][0], segs[-1][1]
    colors = {c['编号']: np.float32(boxes.COLORS[c['颜色']]) / 255 for c in a['颜色块']}
    if paint is None: paint = {c['编号']: [] for c in a['颜色块']}
    from .handmask import Painter
    path = lambda r: r if os.path.isabs(r) else os.path.join(a.get('工程') or '', r)
    painters = {c['编号']: Painter(c, a['遮罩素材'], path) for c in a['颜色块'] if c.get('遮罩')}
    if a.get('人脸椭圆'):
        from . import face
        painters.update({c['编号']: face.Painter(a['人脸椭圆']) for c in a['颜色块'] if c.get('人脸') not in (None, False)})
    say(f'导出 {a["平台"]}：框 {box}（{orient}），帧 {A}–{B - 1}，{len(segs)} 段，解码区 {X0},{Y0} {X1 - X0}×{Y1 - Y0}')
    n = A
    for f in frames(a['原片'], W, H, crop=(X0, Y0, X1 - X0, Y1 - Y0), start=A, count=B - A):
        img = f[y - Y0:y - Y0 + h, x - X0:x - X0 + w]
        img = cv2.resize(img, (OW, OH), interpolation=interp) if interp is not None else img.copy()
        alphas = {}
        for c in a['颜色块']:
            log = paint[c['编号']]
            if c['编号'] in painters:
                al, crop = painters[c['编号']].paint(n)
                al = maskpaint.to_export(al, crop, box, (OW, OH))
                ys, xs = np.nonzero(al > 0.5)
                r = [int(xs.min()), int(ys.min()), int(xs.max()) + 1, int(ys.max()) + 1] if len(ys) else None
                img = img * (1 - al[..., None]) + colors[c['编号']] * al[..., None]
                alphas[c['编号']] = al
            else:
                r = boxes.painted(boxes.block_rect(c, n), box, orient)
                if r: img[r[1]:r[3], r[0]:r[2]] = colors[c['编号']]
            if log and log[-1]['框'] == r and log[-1]['帧'][1] == n - 1: log[-1]['帧'][1] = n
            else: log.append({'帧': [n, n], '框': r})
        yield n, img, alphas
        n += 1
        if n == B: break


def run(a, outs, progress=None, say=print):
    """按 job_args 的参数导出到 outs（每段一个文件路径）。返回每段的帧范围、指纹，和每块颜色块逐帧实际涂的像素。"""
    orient = a['方向']; OW, OH = boxes.OUT[orient]
    segs = a['段']; A, B = segs[0][0], segs[-1][1]
    paint = {c['编号']: [] for c in a['颜色块']}
    encs = [None] * len(segs)
    t0 = time.time(); n = A
    try:
        for n_, img, _ in painted_frames(a, paint, say):
            buf = (np.clip(img, 0, 1) * 65535 + 0.5).astype('<u2').tobytes()
            for k, (sa, sb) in enumerate(segs):
                if sa <= n < sb:
                    if encs[k] is None: encs[k] = _encoder(outs[k], (OW, OH), a['帧率'], a['编码'], a['段音频'][k], color_of(a['原片']))
                    encs[k].stdin.write(buf)
                    if n == sb - 1: _close(encs[k], outs[k])
            n += 1
            if progress: progress(n - A, B - A)
    finally:
        for p in encs:
            if p and p.poll() is None: p.kill()
    if n != B: raise ExportError(f'原片只解出到第 {n - 1} 帧，要导出到第 {B - 1} 帧')
    say(f'编码完 {B - A} 帧，用时 {time.time() - t0:.1f} 秒')
    res = []
    for k, (sa, sb) in enumerate(segs):
        got = count_frames(outs[k])
        if got != sb - sa: raise ExportError(f'第 {k + 1} 段应有 {sb - sa} 帧，实际 {got} 帧：{outs[k]}')
        res.append({'起帧': sa, '止帧': sb - 1, '帧数': sb - sa, '文件': outs[k], 'sha256': sha256(outs[k]),
                    '大小': os.path.getsize(outs[k])})
    return {'段': res, '涂色': {str(k): v for k, v in paint.items()}}


def make_record(a, r, no, files, source, rev, when):
    """导出档案（进 project.json）：M2 认补丁、已知几何对齐、截音频都靠它。
    变换 = 导出画面像素 → 原片像素（和 补丁.变换 同一约定）；颜色块逐帧 = 导出画面上实际涂的像素 [x0,y0,x1,y1)，
    帧号是原片帧号的闭区间，位置不变的连续帧合成一条。"""
    F = boxes.fps_fraction(a['帧率']); orient = a['方向']; box = a['框']; OW = boxes.OUT[orient][0]
    segs = []
    for k, s in enumerate(r['段']):
        au = a['段音频'][k]
        segs.append({'段': k + 1, '文件': files[k], '起帧': s['起帧'], '止帧': s['止帧'], '帧数': s['帧数'],
                     '时长': round(float(s['帧数'] / F), 6), 'sha256': s['sha256'], '大小': s['大小'],
                     '音频': None if au is None else {'起秒': round(au['起'], 6), '起采样': au['起采样'],
                                                     '采样数': au['采样数'], '采样率': au['采样率']}})
    return {'编号': no, '时间': when, '来源': source, '工程版本': rev, '平台': a['平台'],
            **({'单段秒数': a['单段秒数']} if a.get('单段秒数') is not None else {}),
            **({'切分点': a['切分点']} if a.get('切分点') else {}),
            '导出框': a['导出框'],
            '方向': orient, '框': box, '输出尺寸': list(boxes.OUT[orient]), '放大倍数': round(OW / box[2], 6),
            '变换': boxes.export_transform(box, orient),
            '缩放方法': '不缩放' if box[2] == OW else '面积平均' if box[2] > OW else '三次插值',
            '帧率': a['帧率'], '入点': a['段'][0][0], '出点': a['段'][-1][1] - 1,
            '段': segs, '音频': a['音频来源'],
            '颜色块': [{'编号': c['编号'], '颜色': c['颜色'], 'RGB': list(boxes.COLORS[c['颜色']]),
                       '关键帧': c['关键帧'], '逐帧': r['涂色'][str(c['编号'])], **({'遮罩': c['遮罩']} if c.get('遮罩') else {}),
                       **({'手画': c['手画']} if c.get('手画') else {}), **({'人脸': True} if c.get('人脸') not in (None, False) else {})}
                      for c in a['颜色块']],
            '编码': {'视频': 'H.265 libx265 10 位 yuv420p10le hvc1 ' + ('BT.709 tv' if color_of(a['原片'])['709'] else color_of(a['原片'])['setparams'] + ' tv（同原片）'),
                   **a['编码'], '音频': 'AAC'},
            '警告': a['警告']}
