"""色彩标签（第19镜，2026-10-20）：Flow 出的片子标 BT.601（smpte170m）+ sRGB 传输，但 Flow 把素材的 YUV 码值原样搬回来（标签不可信）。
已知答案的合成片：原片按它标的矩阵解（和已知 RGB 对上；按 709 解会差出来）；补丁按**原片**的矩阵解，不看补丁标签；
非 709 原片的成片沿用原片标签、工作区外 YUV 逐位不动、补丁区颜色对；709 原片 + 标 601 的 Flow 补丁照旧按 709；导出按原片的矩阵和标签。跑：uv run pytest -q"""
import json, subprocess

import numpy as np
import pytest

from xiufu import compose
from xiufu.compose import color_of, conv, frames, 任务
from xiufu.project import Project

W, H, N = 320, 180, 6
SW = [(0.85, 0.2, 0.15), (0.15, 0.6, 0.3), (0.2, 0.3, 0.8), (0.9, 0.75, 0.6)]      # 红、绿、蓝、肤色：每块 80×180
PATCH = (0.7, 0.1, 0.6)                                                             # 补丁在 [120, 40, 200, 120) 涂成品红


def _rgb(patch=False):
    f = np.zeros((H, W, 3), np.float32)
    for i, c in enumerate(SW): f[:, i * 80:(i + 1) * 80] = c
    if patch: f[40:120, 120:200] = PATCH
    return f


def _enc(path, img, matrix, tags):
    sp = f'color_primaries={tags[5]}:color_trc={tags[3]}:colorspace={tags[1]}'
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-s', f'{W}x{H}', '-r', '24', '-i', '-',
                          '-vf', f'scale=out_color_matrix={matrix}:out_range=tv:flags=accurate_rnd+full_chroma_int,format=yuv420p10le,setparams={sp}:range=tv',
                          '-c:v', 'libx264', '-qp', '0', *tags, '-color_range', 'tv', path], stdin=subprocess.PIPE)
    for _ in range(N): p.stdin.write((np.clip(img, 0, 1) * 65535 + 0.5).astype(np.uint16).tobytes())
    p.stdin.close(); assert p.wait() == 0


FLOW = ['-colorspace', 'smpte170m', '-color_trc', 'iec61966-2-1', '-color_primaries', 'bt709']


@pytest.fixture(scope='module')
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp('color') / '第19镜'; d.mkdir()
    o601, p601, o709 = str(d / 'ZB_20260105_19镜.mp4'), str(d.parent / '补丁.mp4'), str(d / 'o709.mp4')
    _enc(o601, _rgb(), 'bt601', FLOW)
    _enc(p601, _rgb(True), 'bt601', FLOW)             # 601 原片的导出按 601 编，Flow 原样搬回、标 601
    _enc(o709, _rgb(), 'bt709', ['-colorspace', 'bt709', '-color_trc', 'bt709', '-color_primaries', 'bt709'])
    pf = str(d.parent / '补丁_709码值标601.mp4')
    _enc(pf, _rgb(True), 'bt709', FLOW)               # 709 原片的导出按 709 编，Flow 原样搬回、却标 601
    return o601, p601, o709, pf


def test_decode_follows_tag(clips):
    o601, _, o709, _ = clips
    c = color_of(o601)
    assert c['矩阵'] == 'smpte170m' and not c['709'] and c['标签'] == ['-color_primaries', 'bt709', '-color_trc', 'iec61966-2-1', '-colorspace', 'smpte170m']
    assert color_of(o709)['709'] and conv(o709) == compose.CONV                # 709 片子：转换字符串和以前一样
    f = next(frames(o601, W, H))
    for i, col in enumerate(SW):                                               # 每块中间：和已知 RGB 差不到 1 色阶
        assert np.abs(f[60:120, i * 80 + 20:i * 80 + 60].mean((0, 1)) - col).max() < 1 / 255
    wrong = subprocess.run(['ffmpeg', '-v', 'error', '-i', o601, '-frames:v', '1', '-vf', compose.CONV + ',format=rgb48le', '-f', 'rawvideo', '-'],
                           capture_output=True).stdout
    wrong = np.frombuffer(wrong, np.uint16).reshape(H, W, 3).astype(np.float32) / 65535
    assert np.abs(wrong[60:120, 20:60].mean((0, 1)) - SW[0]).max() > 3 / 255   # 按 709 解（以前的做法）红块差出 3 色阶以上


def _yuv(path):
    b = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-f', 'rawvideo', '-pix_fmt', 'yuv420p10le', '-'], capture_output=True).stdout
    n = W * H * 3 // 2
    return [np.frombuffer(b[i * n * 2:(i + 1) * n * 2], np.uint16) for i in range(len(b) // (n * 2))]


def _proj(tmp_path, orig, patch):
    P = Project.create(str(tmp_path / '修复工程'), orig, shot='19镜')
    P.apply('patch_import', {'files': [patch], 'starts': [0]})
    P.apply('param_set', {'path': '补丁.0.变换', 'value': {'缩放': 1.0, '旋转': 0.0, 'tx': 0.0, 'ty': 0.0}})
    P.apply('param_set', {'path': '补丁.0.替换区', 'value': [[120, 40, 200, 120]]})
    P.apply('param_set', {'path': '补丁.0.羽化', 'value': 0})
    P.apply('param_set', {'path': '补丁.0.调色', 'value': {'方式': '无'}})
    P.apply('param_set', {'path': '工作区', 'value': [80, 20, 160, 120]})
    P.apply('param_set', {'path': '出片', 'value': {'方式': '叠回原片', '编码': 'ffv1', '叠加位深': 10}})
    return P


def test_render_keeps_source_tags_and_pixels(clips, tmp_path):
    o601, p601, _, _ = clips
    P = _proj(tmp_path, o601, p601)
    out = str(tmp_path / 'out.mkv')
    任务(P.compose_cfg(), say=lambda s: None).run('full', out=out)
    st = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries',
                                    'stream=color_space,color_transfer,color_primaries', '-of', 'json', out], capture_output=True, text=True).stdout)['streams'][0]
    assert (st['color_space'], st['color_transfer'], st['color_primaries']) == ('smpte170m', 'iec61966-2-1', 'bt709')
    Yo, Yn = _yuv(o601), _yuv(out)
    assert len(Yn) == N
    for a, b in zip(Yo, Yn):                                                   # 工作区外（左边 80 列、右边 80 列的亮度）逐位不动
        ya, yb = a[:W * H].reshape(H, W), b[:W * H].reshape(H, W)
        assert (ya[:, :80] == yb[:, :80]).all() and (ya[:, 240:] == yb[:, 240:]).all()
    f = next(frames(out, W, H))                                                # 补丁区：按成片自己的标签解回来是补丁的颜色
    assert np.abs(f[60:100, 140:180].mean((0, 1)) - PATCH).max() < 1.5 / 255
    assert np.abs(f[60:120, 20:60].mean((0, 1)) - SW[0]).max() < 1 / 255


def test_flow_patch_on_709_original(clips, tmp_path):
    """709 原片 + Flow 补丁（码值是 709 的，标签却是 601）：补丁按原片的 709 解，颜色对；成片标 709。"""
    _, _, o709, pf = clips
    P = _proj(tmp_path, o709, pf)
    out = str(tmp_path / 'out.mkv')
    任务(P.compose_cfg(), say=lambda s: None).run('full', out=out)
    assert color_of(out)['709']
    f = next(frames(out, W, H))
    assert np.abs(f[60:100, 140:180].mean((0, 1)) - PATCH).max() < 1.5 / 255
    wrong = next(frames(pf, W, H))                       # 按补丁自己的 601 标签解：品红差出来
    assert np.abs(wrong[60:100, 140:180].mean((0, 1)) - PATCH).max() > 3 / 255


def test_export_follows_original(clips, tmp_path):
    """导出给 Flow 的素材按原片的矩阵和标签编：601 原片 → 标 601、码值按 601；解回来是原片的颜色。"""
    from xiufu import export
    o601, _, _, _ = clips
    P = Project.create(str(tmp_path / '修复工程'), o601, shot='19镜')
    P.apply('box_add', {'orient': '横', 'rect': [0, 0, 320]})
    a = export.job_args(P, 1, 'H3')
    outs = [str(tmp_path / 'e.mp4')]
    export.run(a, outs, say=lambda s: None)
    c = color_of(outs[0])
    assert c['标签'] == color_of(o601)['标签']
    f = next(frames(outs[0], 1920, 1080))
    assert np.abs(f[400:700, 120:360].mean((0, 1)) - SW[0]).max() < 1.5 / 255     # 放大 6 倍后红块中间
