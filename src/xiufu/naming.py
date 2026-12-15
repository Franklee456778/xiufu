"""命名规则（用户 2026-10-17 定）。

补丁：ZB_日期_镜号补丁01.mp4，同一镜号往下排；Flow 多段共用一个号再按段加 _1、_2
导出：ZB_日期_镜号导出01.mp4，Flow 多段同样加 _1、_2
成片：ZB_日期_镜号修复_V1.mp4，每改一版 V 号加 1
人脸涂绿整幅出片：ZB_日期_镜号绿脸01.mp4（在 导出/）
提升画质素材（@视频1）：ZB_日期_镜号提升画质01.mp4（在 提升画质/），超长分段加 _1、_2；同名 _6帧验收.jpg、_报告.json
日期 = 导入 / 导出 / 出片当天（8 位）；用过的号不再用。
"""
import datetime, os, re

_SHOT = re.compile(r'第?\s*(\d+)\s*镜')


def today():
    return datetime.date.today().strftime('%Y%m%d')


def shot_from_path(path):
    """从文件名往上逐级找「第15镜 / 15镜 / 07镜」，返回「15镜」这样的写法（数字照原样）；找不到返回 None。"""
    p = os.path.abspath(path)
    parts = [os.path.splitext(os.path.basename(p))[0]]
    d = os.path.dirname(p)
    while d and d != os.path.dirname(d):
        parts.append(os.path.basename(d)); d = os.path.dirname(d)
    for s in parts:
        m = _SHOT.search(s)
        if m: return f'{m.group(1)}镜'
    return None


def _seg(seg):
    return f'_{seg}' if seg else ''


def patch_name(shot, no, seg=None, ext='.mp4', date=None):
    return f'ZB_{date or today()}_{shot}补丁{no:02d}{_seg(seg)}{ext}'


def export_name(shot, no, seg=None, ext='.mp4', date=None):
    return f'ZB_{date or today()}_{shot}导出{no:02d}{_seg(seg)}{ext}'


def face_name(shot, no, ext='.mp4', date=None):
    """人脸涂绿的整幅出片：ZB_日期_镜号绿脸01.mp4（在 工程/导出/）。"""
    return f'ZB_{date or today()}_{shot}绿脸{no:02d}{ext}'


def next_face_no(folder, shot):
    """下一个没用过的绿脸号（按文件夹里已有的文件，不看日期）。"""
    pat = re.compile(rf'^ZB_\d{{8}}_{re.escape(shot)}绿脸(\d+)\.')
    nos = [int(m.group(1)) for f in (os.listdir(folder) if os.path.isdir(folder) else []) if (m := pat.match(f))]
    return max(nos, default=0) + 1


def upscale_tag(route='人头模糊'):
    if route == '人头模糊': return '深度模糊'
    if route == '原片': return '原片直切'
    return '深度视频'


def upscale_name(shot, no, seg=None, ext='.mp4', date=None, route='人头模糊'):
    """转深度素材命名：结尾严格为「深度模糊」（带模糊）或「深度视频」（纯全帧深度），如 ZB_20260107_15镜01_深度模糊.mp4。"""
    return f'ZB_{date or today()}_{shot}{no:02d}{_seg(seg)}_{upscale_tag(route)}{ext}'


def output_name(shot, v, ext='.mp4', date=None):
    return f'ZB_{date or today()}_{shot}修复_V{v}{ext}'
