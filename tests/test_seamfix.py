"""成片接缝修整（0.5）：现做「底片」和「成片」（成片 = 底片在一块方形里整体偏色 +6 色阶，模拟达芬奇合成的补丁接缝）→
参考片素材 → 反推替换区 → YUV 增量出片：裁切框外逐位不动，替换区里的背景被拉回底片，「人物」（和底片差很多的块）原样。跑：uv run pytest -q"""
import subprocess

import numpy as np
import pytest

from xiufu import reference
from xiufu.compose import yuv_frames, 任务
from xiufu.project import Project, ProjectError

W, H, N = 320, 240, 16
SQ = (100, 60, 260, 200)          # 替换区（原片坐标）
PER = (150, 110, 200, 200)        # 替换区里的「人物」（贴着替换区下沿，像站着的人）


def _enc(path, frames, codec=('libx264', '-qp', '0')):
    p = subprocess.Popen(['ffmpeg', '-v', 'error', '-y', '-f', 'rawvideo', '-pix_fmt', 'rgb48le', '-s', f'{W}x{H}', '-r', '24', '-i', '-',
                          '-vf', 'scale=out_color_matrix=bt709:out_range=tv', '-c:v', codec[0], *codec[1:], '-pix_fmt', 'yuv420p10le',
                          '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', path], stdin=subprocess.PIPE)
    for f in frames: p.stdin.write((np.clip(f, 0, 1) * 65535 + 0.5).astype(np.uint16).tobytes())
    p.stdin.close(); assert p.wait() == 0


@pytest.fixture(scope='module')
def clips(tmp_path_factory):
    d = tmp_path_factory.mktemp('seam') / '第09镜'; d.mkdir()
    rng = np.random.default_rng(1)
    base = np.clip(0.45 + 0.03 * np.cos(np.mgrid[:H, :W][1] / 15)[..., None] + rng.normal(0, 0.004, (H, W, 3)), 0, 1).astype(np.float32)
    plate = [np.roll(base, k, 1) for k in range(N)]
    out = []
    for f in plate:
        g = f.copy(); x0, y0, x1, y1 = SQ; g[y0:y1, x0:x1] += 6 / 255
        g[PER[1]:PER[3], PER[0]:PER[2]] = (0.85, 0.6, 0.5); out.append(g)     # 人物：和底片差很多
    a, b = str(d / 'ZB_20260105_09镜底片.mp4'), str(d / 'ZB_20260105_09镜成片.mp4')
    _enc(a, plate); _enc(b, out)
    return d, a, b


def test_seamfix_yuv(clips, tmp_path):
    d, plate, film = clips
    P = Project.create(str(tmp_path / '修复工程'), film, shot='09镜')
    a = reference.job_args(P, '底片', {'种类': '参考片', '文件': plate, '裁切': [40, 20, 260, 220], '缩放': '自动'}, 'j1')
    a['out'] = str(tmp_path / 'ref')
    r = reference.run(a, say=lambda s: None)
    assert r['缩放'] in reference.ALGOS and set(r['缩放比较']) == set(reference.ALGOS)
    P.apply('asset_add', {'name': '底片', 'file': r['文件'], 'crop': a['裁切'], 'kind': '参考片', 'ref': {'缩放': r['缩放'], '解码': '标准'}})
    b = reference.job_args(P, '区', {'种类': '替换区反推', '参考片': '底片', '间隔': 4, '窗口': 21}, 'j2'); b['out'] = str(tmp_path / 'reg')
    rr = reference.run(b, say=lambda s: None)
    m = np.load(rr['文件'])[0, 0] > 127
    want = np.zeros((220, 260), bool); want[SQ[1] - 20:SQ[3] - 20, SQ[0] - 40:SQ[2] - 40] = True
    from scipy import ndimage as nd
    assert (m & want).sum() > 0.99 * want.sum() and not (m & ~nd.binary_dilation(want, iterations=11)).any()   # 包住方形，往外不超过半个窗口
    P.apply('asset_add', {'name': '替换区', 'file': rr['文件'], 'crop': a['裁切'], 'objects': ['替换区']})
    P.apply('op_add', {'kind': '成片接缝修整', 'params': {'参考片': '底片', '替换区': '替换区#替换区', '颜色规则': [], '宽羽化': 30, '地板': None,
                                                         '差判': {'阈': 30, '窗': 15, '开': 2, '闭': 4}}})
    with pytest.raises(ProjectError): P.apply('op_add', {'kind': '成片接缝修整', 'params': {'乱写': 1}})
    P.apply('param_set', {'path': '出片', 'value': {'方式': '叠回原片', '编码': 'ffv1'}})
    assert any('增量' in x for x in P.problems())                         # 增量工序不能用在叠回原片里
    P.apply('param_set', {'path': '出片', 'value': {'方式': 'YUV增量', '编码': 'x265', 'crf': 4}})
    assert P.problems() == []
    T = 任务(P.compose_cfg(), say=lambda s: None); T.prepare()
    from xiufu.compose import frames as rgb
    O = list(yuv_frames(film, W, H)); n = 8
    buf = O[n].copy(); T.ops[0].增量(buf, n)
    Y0, Y1 = O[n][:W * H].reshape(H, W), buf[:W * H].reshape(H, W)
    out = np.ones((H, W), bool); out[20:240, 40:300] = False
    assert np.array_equal(Y0[out], Y1[out])                                # 裁切框外逐位不动
    bg = Y1[70:100, 110:250].astype(int) - Y0[70:100, 110:250]
    per = Y1[PER[1] + 12:PER[3] - 12, PER[0] + 12:PER[2] - 12].astype(int) - Y0[PER[1] + 12:PER[3] - 12, PER[0] + 12:PER[2] - 12]
    assert bg.mean() < -15 and np.abs(per).max() <= 1                     # 背景拉回底片（−6 色阶 ≈ −20 码值），人物原样
    r = T.run('test', want=[n], out=str(tmp_path / '样张'))
    assert r['frames'] == [n]
