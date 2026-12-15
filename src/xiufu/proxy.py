"""代理文件：给 Mac 程序播放、逐帧拖动用（ProRes 422 Proxy，苹果自带的 prores_videotoolbox 编码）。
Windows 没有苹果编码器：H.264 全 I 帧（每帧都是关键帧，逐帧拖动不卡）8 位 + AAC，放 代理.mp4，网页界面（WebView2）能直接播。

- 长边超过 3840 的（8K）缩到 4K；1080、4K 原片保持原尺寸
- 画面第 0 帧的时间是 0，第 n 帧在 n / 帧率；带音频（原片音轨，或工程设的音频文件，按「音频起点」对齐第 0 帧），PCM
- 放在 工程/缓存/代理.mov，旁边 代理.json 记生成时原片和音频的情况；原片或音频设置变了就算过期，要重做
- 可以删掉，随时重建；不进工程版本历史
"""
import json, os, subprocess, time

from . import plat
from .media import audio_streams, video_start

MAX_SIDE = 3840
FILE, META = os.path.join('缓存', '代理.mp4' if plat.IS_WIN else '代理.mov'), os.path.join('缓存', '代理.json')
# 网页界面用的代理（浏览器播不了 ProRes）：Windows 的代理本来就是 H.264 全 I 帧，直接用；Mac 另做一份，不动 Mac 程序用的 代理.mov
WEB_FILE, WEB_META = (FILE, META) if plat.IS_WIN else (os.path.join('缓存', '代理_网页.mp4'), os.path.join('缓存', '代理_网页.json'))


def size_for(W, H):
    k = min(1.0, MAX_SIDE / max(W, H))
    if k == 1.0: return W, H
    return round(W * k / 2) * 2, round(H * k / 2) * 2


def signature(d):
    """决定代理要不要重做的东西：原片（路径、大小、修改时间）+ 音频设置。"""
    from .compose import color_of
    o = d['原片']; m = color_of(o['文件'])['矩阵'] if os.path.exists(o['文件']) else 'bt709'
    return {'原片': [o['文件'], o['大小'], o['修改时间']], '音频': d.get('音频'), '音频起点': float(d.get('音频起点') or 0.0),
            **({'矩阵': m} if m != 'bt709' else {})}      # 非 709 原片：按矩阵换算后的代理（10-20 起），旧代理重做


def status(P, web=False):
    d = P.data
    meta_f, file = (P.path(WEB_META), P.path(WEB_FILE)) if web else (P.path(META), P.path(FILE))
    if not (os.path.exists(meta_f) and os.path.exists(file)): return {'状态': '没有'}
    with open(meta_f, encoding='utf-8') as f: meta = json.load(f)
    return dict(meta, 状态='有' if meta.get('签名') == signature(d) else '过期', 文件=file)


def job_args(P, web=False):
    d = P.data; o = d['原片']
    au = None
    if d.get('音频'):
        st = audio_streams(d['音频'])
        if st: au = {'文件': d['音频'], '起': float(d.get('音频起点') or 0.0)}
    elif audio_streams(o['文件']):
        au = {'文件': o['文件'], '起': video_start(o['文件'])}
    return {'原片': o['文件'], '宽': o['宽'], '高': o['高'], '帧数': o['帧数'], '帧率': o['帧率'],
            '视频起点': video_start(o['文件']), '音频': au, '签名': signature(d),
            'out': P.path(WEB_FILE if web else FILE), 'meta': P.path(WEB_META if web else META), 'h264': bool(web or plat.IS_WIN)}


def run(a, progress=None, say=print):
    PW, PH = size_for(a['宽'], a['高'])
    h264 = a.get('h264', plat.IS_WIN)
    tmp = a['out'][:-4] + '.tmp' + a['out'][-4:]
    os.makedirs(os.path.dirname(a['out']), exist_ok=True)
    vf = 'setpts=PTS-STARTPTS'
    from .compose import color_of
    m = color_of(a['原片'])['矩阵']                     # 代理一律 709：原片标了别的矩阵（Flow 的 601）就换算过来
    if (PW, PH) != (a['宽'], a['高']) or m != 'bt709':
        vf += (f',scale={PW}:{PH}:flags=lanczos+accurate_rnd+full_chroma_int:in_range=tv:out_range=tv'
               f':in_color_matrix={m}:out_color_matrix=bt709')
    vf += ',setparams=color_primaries=bt709:color_trc=bt709:colorspace=bt709:range=tv'
    cmd = ['ffmpeg', '-y', '-v', 'error', '-nostats', '-progress', 'pipe:1', '-i', a['原片']]
    au = a['音频']
    if au and au['文件'] != a['原片']: cmd += ['-i', au['文件']]
    cmd += ['-map', '0:v:0']
    if au:
        cmd += ['-map', '0:a:0' if au['文件'] == a['原片'] else '1:a:0',
                '-af', f'atrim=start={au["起"]:.6f},asetpts=PTS-STARTPTS', *(['-c:a', 'aac', '-b:a', '256k'] if h264 else ['-c:a', 'pcm_s16le'])]
    if h264:
        venc, kind = ['-c:v', 'libx264', '-preset', 'veryfast', '-crf', '16', '-g', '1', '-pix_fmt', 'yuv420p', '-movflags', '+faststart'], 'H.264 全 I 帧'
    else:
        venc, kind = ['-c:v', 'prores_videotoolbox', '-profile:v', 'proxy', '-pix_fmt', 'p210le'], 'ProRes 422 Proxy'
    cmd += ['-vf', vf, '-fps_mode', 'passthrough', *venc, '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709',
            '-color_range', 'tv', tmp]
    say(f'代理：{a["宽"]}×{a["高"]} → {PW}×{PH}，{kind}，音频：{au["文件"] if au else "无"}')
    t0 = time.time()
    p = subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True)
    for line in p.stdout:
        if line.startswith('frame=') and progress:
            progress(min(int(line[6:].strip() or 0), a['帧数']), a['帧数'])
    if p.wait(): raise RuntimeError(f'生成代理失败（ffmpeg 退出码 {p.returncode}）')
    from .export import count_frames
    got = count_frames(tmp)
    if got != a['帧数']: raise RuntimeError(f'代理有 {got} 帧，原片 {a["帧数"]} 帧，对不上')
    os.replace(tmp, a['out'])
    meta = {'宽': PW, '高': PH, '帧数': a['帧数'], '帧率': a['帧率'], '有音频': bool(au),
            '签名': a['签名'], '时间': time.strftime('%Y-%m-%d %H:%M:%S'), '用时': round(time.time() - t0, 1)}
    with open(a['meta'], 'w', encoding='utf-8') as f: json.dump(meta, f, ensure_ascii=False)
    say(f'代理完成，用时 {meta["用时"]} 秒')
    return dict(meta, 文件=a['out'])
