"""素材：先做好一次、缓存起来给工序用的东西（0.5 起）。现在有遮罩、参考片（reference.py）。

工程里「素材」是一个列表：
  {"名字": "头话筒", "种类": "遮罩", "文件": "缓存/素材/头话筒/遮罩.npy", "裁切": [x, y, 宽, 高], "对象": ["头", "话筒"],
   "画面": "原片" | "补丁:补丁02", "帧数": 311, "生成": {...怎么做的：SAM 提示、第二遍用的帧...} | null, "备注": "..."}
- 遮罩文件是 numpy 的 .npy：形状 (帧数, 对象数, 高, 宽)，uint8 0–255（SAM 的软概率 ×255），在原片坐标的「裁切」框里
  （补丁上跟踪的也是变换到原片坐标后的）。读的时候用 mmap，不整个读进内存
- 工序参数里用「素材名#对象」引用：对象写序号（#0）或名字（#头）
- 「倍数」（可选，默认 1）：遮罩比裁切小几倍（8K 上为省事在半分辨率跟踪：倍数 2，遮罩 = 裁切 / 2）；用的工序自己放大
- 帧数 1 的遮罩是静态的（每帧都用这一张，如反推出来的替换区）
- 参考片：{"种类": "参考片", "文件": 差.npy（帧, 高, 宽, 3）float16 = 原片 − 参考片（8 位刻度）, "裁切", "来源": 底片路径, "缩放", "解码"}
- 软件自己生成的放 工程/缓存/素材/<名字>/（可删了重做）；以前在软件外做的可以登记进来（文件留在原处）
"""
import os
import numpy as np


class AssetError(Exception): pass


def parse_ref(ref):
    if not isinstance(ref, str) or '#' not in ref: raise AssetError(f'遮罩引用要写成「素材名#对象」：{ref!r}')
    name, obj = ref.rsplit('#', 1)
    return name, obj


def obj_index(rec, obj):
    objs = rec.get('对象') or []
    if obj.isdigit():
        i = int(obj)
        if objs and i >= len(objs): raise AssetError(f'素材「{rec["名字"]}」没有第 {i} 个对象（有 {objs}）')
        return i
    if obj not in objs: raise AssetError(f'素材「{rec["名字"]}」没有对象「{obj}」（有 {objs}）')
    return objs.index(obj)


def check_mask_file(path, crop, n_frames=None, scale=1):
    """登记前核对遮罩文件：形状 (帧, 对象, 高, 宽)、uint8、和裁切大小 / 倍数一致。返回 (帧数, 对象数)。"""
    if not os.path.exists(path): raise AssetError(f'遮罩文件不存在：{path}')
    try: A = np.load(path, mmap_mode='r')
    except Exception as e: raise AssetError(f'读不了遮罩文件 {path}：{e}')
    if A.ndim != 4 or A.dtype != np.uint8:
        raise AssetError(f'遮罩要是 (帧, 对象, 高, 宽) 的 uint8，这个是 {A.shape} {A.dtype}')
    if crop and (A.shape[2] * scale, A.shape[3] * scale) != (crop[3], crop[2]):
        raise AssetError(f'遮罩大小 {A.shape[3]}×{A.shape[2]}（倍数 {scale}）和裁切 {crop[2]}×{crop[3]} 对不上')
    if n_frames is not None and A.shape[0] not in (n_frames, 1):
        raise AssetError(f'遮罩 {A.shape[0]} 帧，原片 {n_frames} 帧，对不上')
    return int(A.shape[0]), int(A.shape[1])


class Mask:
    """一份遮罩里的一个对象：raw(n) = 第 n 帧（裁切大小 uint8）；crop 原片坐标；ox, oy = 裁切左上角在工作区里的位置。"""

    def __init__(self, arr, idx, rec, ws):
        self.A, self.i, self.rec = arr, idx, rec
        self.crop = tuple(rec['裁切'])
        self.scale = rec.get('倍数', 1)
        X0, Y0, W, H = ws
        self.ox, self.oy = self.crop[0] - X0, self.crop[1] - Y0
        if self.ox < 0 or self.oy < 0 or self.ox + self.crop[2] > W or self.oy + self.crop[3] > H:
            raise AssetError(f'遮罩「{rec["名字"]}」的裁切 {list(self.crop)} 超出工作区 {list(ws)}（param_set 工作区 放大）')

    def raw(self, n):
        return self.A[min(n, len(self.A) - 1), self.i]


def check_key_dir(path, n_frames):
    import glob
    if not os.path.isdir(path): raise AssetError(f'抠像结果文件夹不存在：{path}')
    n = len(glob.glob(os.path.join(path, 'dk_*.exr')))
    if n != n_frames: raise AssetError(f'抠像结果 {n} 帧，原片 {n_frames} 帧')
    return n


def check_reference_file(path, crop, n_frames):
    if not os.path.exists(path): raise AssetError(f'参考片缓存不存在：{path}')
    A = np.load(path, mmap_mode='r')
    if A.ndim != 4 or A.shape[3] != 3 or A.shape[1:3] != (crop[3], crop[2]):
        raise AssetError(f'参考片缓存要是 (帧, 高, 宽, 3) 且和裁切 {crop[2]}×{crop[3]} 一致，这个是 {A.shape}')
    if A.shape[0] != n_frames: raise AssetError(f'参考片缓存 {A.shape[0]} 帧，原片 {n_frames} 帧')
    return int(A.shape[0])


class Assets:
    def __init__(self, cfg, ws):
        self.recs = {a['名字']: a for a in cfg.get('素材') or []}
        self.ws = ws
        self._arr = {}

    def reference(self, name):
        """参考片：返回 (差的数组 mmap，素材记录)。"""
        rec = self.recs.get(name)
        if rec is None or rec.get('种类') != '参考片': raise AssetError(f'没有叫「{name}」的参考片素材（有 {list(self.recs)}）')
        if name not in self._arr: self._arr[name] = np.load(rec['文件'], mmap_mode='r')
        return self._arr[name], rec

    def mask(self, ref):
        name, obj = parse_ref(ref)
        rec = self.recs.get(name)
        if rec is None: raise AssetError(f'没有叫「{name}」的素材（有 {list(self.recs)}）')
        if rec.get('种类') != '遮罩': raise AssetError(f'素材「{name}」不是遮罩')
        if name not in self._arr: self._arr[name] = np.load(rec['文件'], mmap_mode='r')
        return Mask(self._arr[name], obj_index(rec, obj), rec, self.ws)
