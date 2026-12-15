"""第21镜（成片接缝修整，YUV 增量出片）回归：临时工程 + 固定参数 → 每帧送编码器的 yuv420p10le 的 md5 和基准比。
基准 第21镜_基准.md5 = 原型脚本 6_人物颜色保护并出片_V8.py 的 apply() 逐帧 md5（2026-10-20，用户认可的 V8）。
参考片差缓存（8K 解码约 5 分钟，1.1G，不进 git）：用 第21镜/修复工程 里已建的，或 接缝调色/缓存/DL.npy；都没有就提示先建。
用法：python 第21镜.py 临时目录 [--make-baseline]"""
import glob, hashlib, os, sys
import numpy as np, cv2

R = os.environ.get('XIUFU_S21') or sys.exit('先设环境变量 XIUFU_S21 = 第21镜文件夹')
V2 = (sorted(glob.glob(R + '/ZB_*_21镜头_*V2.mp4')) or [R + '/没找到 ZB_日期_21镜头_…V2.mp4'])[0]   # 原片（V2）
HERE = os.path.dirname(os.path.abspath(__file__))
W, H = 1920, 1080


def cache():
    fs = sorted(glob.glob(R + '/修复工程/缓存/素材/底片/差_*.npy'), key=os.path.getmtime) + [R + '/接缝调色/缓存/DL.npy']
    return next((f for f in fs if os.path.exists(f)), None)


def tool_md5(tmp):
    from xiufu.project import Project
    from xiufu.compose import 任务, yuv_frames
    P = Project.create(os.path.join(tmp, '第21镜工程'), V2, shot='21镜', source='回归')
    m = cv2.imread(R + '/接缝调色/替换区_裁切400-1250x0-900.png', cv2.IMREAD_UNCHANGED)
    np.save(os.path.join(tmp, '替换区.npy'), ((m > 127) * 255).astype(np.uint8)[None, None])
    A = lambda c, a: P.apply(c, a, '回归')
    A('asset_add', {'name': '底片', 'file': cache(), 'crop': [400, 0, 850, 900], 'kind': '参考片', 'ref': {'缩放': 'lanczos', '解码': '默认'}})
    A('asset_add', {'name': '替换区', 'file': os.path.join(tmp, '替换区.npy'), 'crop': [400, 0, 850, 900], 'objects': ['替换区']})
    A('param_set', {'path': '出片', 'value': {'方式': 'YUV增量', '编码': 'x265', 'crf': 4}})
    A('op_add', {'kind': '成片接缝修整', 'params': {'参考片': '底片', '替换区': '替换区#替换区', '修正排除': [[1200, 0, 1920, 1080], [0, 880, 1920, 1080]]}})
    T = 任务(P.compose_cfg(), say=lambda s: None); T.prepare()
    out = []
    for i, buf in enumerate(yuv_frames(V2, W, H)):
        for op in T.ops: op.增量(buf, i)
        out.append(f'{i} {hashlib.md5(buf.tobytes()).hexdigest()}')
    return out


def prototype_md5():
    """原型脚本原样执行（读图换成 cv2，缓存、替换区指到上面那两份）。"""
    src = open(R + '/接缝调色/6_人物颜色保护并出片_V8.py', encoding='utf-8').read()
    src = src[:src.index('TAG=[')].replace('from PIL import Image\n', 'import cv2\n') \
        .replace("np.asarray(Image.open(f'{S}/region.png'))", f"cv2.imread({R + '/接缝调色/替换区_裁切400-1250x0-900.png'!r}, cv2.IMREAD_UNCHANGED)") \
        .replace("np.load(f'{S}/DL.npy',mmap_mode='r')", f"np.load({cache()!r},mmap_mode='r')").replace('sys.path.insert(0,S)', f'sys.path.insert(0,{R + "/接缝调色"!r})')
    assert 'Image.open' not in src and "{S}/DL" not in src
    cwd = os.getcwd(); os.chdir(R); sys.argv = ['x', 'none']; g = {}
    exec(compile(src, 'V8', 'exec'), g); os.chdir(cwd)
    from xiufu.compose import yuv_frames
    return [f'{i} {hashlib.md5(g["apply"](i, buf).tobytes()).hexdigest()}' for i, buf in enumerate(yuv_frames(V2, W, H))]


if __name__ == '__main__':
    tmp = sys.argv[1]
    if not cache(): print('第21镜 – 跳过：没有参考片差缓存（在 第21镜/修复工程 里 reference_build 建一次，约 5 分钟）'); sys.exit(0)
    base = os.path.join(HERE, '第21镜_基准.md5')
    if '--make-baseline' in sys.argv:
        open(base, 'w').write('\n'.join(prototype_md5()) + '\n'); print('基准已写', base); sys.exit(0)
    got = tool_md5(tmp)
    want = open(base).read().split('\n')[:-1]
    bad = [g for g, w in zip(got, want) if g != w]
    if len(got) == len(want) and not bad: print(f'第21镜 ✓ {len(got)} 帧 YUV 和 V8 原型全同')
    else: print(f'第21镜 ✗ {len(bad)} 帧不同（共 {len(got)} / 基准 {len(want)}）')
