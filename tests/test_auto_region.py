"""自动替换区贴边（用户 10-21：导出框贴着画面边画，一键求解报「替换区放不下」）：
补丁画到画面边的那一边不用接缝，替换区一直到边上；颜色块贴着补丁边、那里又不是画面边，就让接缝往颜色块里收一点并提示，不报错停下。"""
import numpy as np
import pytest

from xiufu import auto

H, W = 120, 160


def _an(ws, frame=(1920, 1080)):
    p = np.full((H, W), 1.0, np.float32)          # 平坦、全段一致：哪里放接缝都一样
    return dict(med=p.copy(), p95=p, trans=np.zeros_like(p), tex=np.zeros_like(p), ok=np.ones((H, W), bool), ws=ws, frame=frame, res=1.0)


def test_frame_edges_need_no_seam():
    core = np.zeros((H, W), bool); core[30:80, 0:50] = True               # 颜色块贴着左边
    with pytest.raises(RuntimeError): auto.find_region(_an([0, 300, W, H]), core, 6)
    rects, _, f, note = auto.region_with_fallback(_an([0, 300, W, H]), core, 6)   # 工作区左边 = 画面左边
    assert min(r[0] for r in rects) == 0 and f == 6 and '画面边' in note
    core = np.zeros((H, W), bool); core[60:H, 60:100] = True              # 贴着下边
    rects, _, f, note = auto.region_with_fallback(_an([400, 1080 - H, W, H]), core, 6)   # 工作区下边 = 画面下边
    assert max(r[3] for r in rects) == H
    # 颜色块离边远、照常放得下：和以前一样（不会因为工作区挨着画面边就拉到边上）
    core = np.zeros((H, W), bool); core[40:80, 40:100] = True
    rects, _, f, note = auto.region_with_fallback(_an([0, 300, W, H]), core, 6)
    assert min(r[0] for r in rects) >= 6 and note is None


def test_core_touching_patch_edge_falls_back():
    core = np.zeros((H, W), bool); core[30:80, 0:50] = True
    an = _an([40, 300, W, H])                                               # 左边不是画面边：外面还有原片
    with pytest.raises(RuntimeError, match='放不下'): auto.find_region(an, core, 6)
    rects, _, f, note = auto.region_with_fallback(an, core, 6)
    assert f == 6 and '往颜色块里收' in note and min(r[0] for r in rects) >= 6
    rects, _, f, note = auto.region_with_fallback(an, np.ones((H, W), bool), 6)        # 颜色块占满：接缝收进去一圈，照样出结果
    assert '往颜色块里收' in note
    bad = _an([40, 300, W, H]); bad['ok'][:] = False                                     # 补丁根本没盖住：才报错
    with pytest.raises(RuntimeError, match='放不下'): auto.region_with_fallback(bad, core, 6)
