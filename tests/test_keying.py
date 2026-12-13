"""抠像（0.5）：不跑 Fusion——现做 Delta Keyer 那样的 EXR（预乘 RGBA）登记成抠像素材，出「透明」成片（ProRes 4444），
核对透明通道、边缘仿色（半透明圈的颜色 = 紧挨着的不透明颜色，不带绿）、项目检查。Fusion 本身另有实跑核对（README）。跑：uv run pytest -q"""
import os, subprocess

os.environ.setdefault('OPENCV_IO_ENABLE_OPENEXR', '1')
import numpy as np, cv2
import pytest

from xiufu import keying
from xiufu.compose import 任务
from xiufu.project import Project, ProjectError

W, H, N = 160, 96, 6


@pytest.fixture
def keyed(tmp_path):
    src = str(tmp_path / 'ZB_20260105_09镜绿幕.mp4')
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'color=c=0x00D000:s={W}x{H}:r=24', '-frames:v', str(N),
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', src], check=True)
    d = tmp_path / 'dk'; d.mkdir()
    yy, xx = np.mgrid[:H, :W]
    r = np.hypot(xx - 80, yy - 48)
    al = np.clip((30 - r) / 4, 0, 1).astype(np.float32)          # 一个圆，边上 4 像素半透明
    col = np.zeros((H, W, 3), np.float32); col[...] = (0.8, 0.5, 0.3)
    col[(al > 0) & (al < 0.97)] = (0.1, 0.9, 0.1)                  # 半透明圈的颜色带绿（Delta Keyer 边上常见）
    for n in range(N):
        pm = col * al[..., None]
        cv2.imwrite(str(d / f'dk_{n:04d}.exr'), np.dstack([pm[..., ::-1], al]).astype(np.float32))
    return tmp_path, src, str(d), al


def test_transparent_output(keyed):
    tmp, src, d, al0 = keyed
    P = Project.create(str(tmp / '修复工程'), src, shot='09镜')
    with pytest.raises(ProjectError, match='帧'): P.apply('asset_add', {'name': '人', 'file': str(tmp), 'crop': [0, 0, W, H], 'kind': '抠像'})
    P.apply('asset_add', {'name': '人', 'file': d, 'crop': [0, 0, W, H], 'kind': '抠像', 'ref': {'幕色': [0, 0.8, 0]}})
    P.apply('param_set', {'path': '出片', 'value': {'方式': '透明', '抠像': '没有'}})
    assert any('抠像素材' in x for x in P.problems())
    P.apply('param_set', {'path': '出片', 'value': {'方式': '透明', '抠像': '人', '边缘仿色': 0.97, 'ProRes': '4444'}})
    assert P.problems() == []
    rgb, al = keying.read_exr(os.path.join(d, 'dk_0000.exr'))
    assert np.abs(al - al0).max() < 1e-6 and np.abs(rgb[48, 80] - [0.8, 0.5, 0.3]).max() < 1e-5      # 预乘 → 直通
    rgb2, _ = keying.finish_frame(rgb, al, {'边缘仿色': 0.97})
    ring = (al0 > 0.05) & (al0 < 0.97)
    assert np.abs(rgb2[ring] - [0.8, 0.5, 0.3]).max() < 0.02                                    # 半透明圈换成里面的颜色，不带绿
    out = str(tmp / 'o.mov')
    T = 任务(P.compose_cfg(), say=lambda s: None)
    T.run('full', out=out)
    pf = subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=pix_fmt,codec_name,profile',
                         '-of', 'csv=p=0', out], capture_output=True, text=True).stdout
    assert 'prores' in pf and 'yuva' in pf
    b = subprocess.run(['ffmpeg', '-v', 'error', '-i', out, '-frames:v', '1', '-f', 'rawvideo', '-pix_fmt', 'yuva444p16le', '-'],
                       capture_output=True).stdout
    a = np.frombuffer(b, np.uint16).reshape(4, H, W)[3].astype(np.float32) / 65535
    assert np.abs(a - al0).max() < 0.002                                                       # 透明通道原样（12 位）
