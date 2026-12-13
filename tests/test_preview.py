"""人工审核（2026-10-21 用户定）：替换区修改（笔刷加减，整段或一段）、出预览、审核记录。
测试视频同 test_ops：原片 = testsrc2；补丁 = 原片在替换区 R 里改过（红块、绿块、低频偏色），替换区外和原片一样。跑：uv run pytest -q"""
import json

import numpy as np
import pytest

from xiufu.compose import frames, 任务
from xiufu.project import ProjectError

from test_ops import GREEN, H, N, R, RED, W, _project, media  # noqa: F401（media 是夹具）


def _stroke(pts, d=12, erase=False):
    return {'粗': d, '擦': erase, '点': pts}


def _frames(P):
    T = 任务(P.compose_cfg(), say=lambda s: None)
    T.prepare()
    return T, [T.compose(oc, n)[0] for n, (_, oc) in enumerate(T.orig_frames()) if n < N]


def _mid(b):
    return (b[1] + b[3]) // 2, (b[0] + b[2]) // 2


def test_commands(media, tmp_path):
    P = _project(media, tmp_path)
    r = P.apply('region_stroke_add', {'patch': 0, 'stroke': _stroke([[100, 80], [120, 80]])})
    assert r['笔数'] == 1 and r['范围'] is None
    P.apply('region_stroke_add', {'patch': 0, 'stroke': _stroke([[190, 75]], 30, True), 'frames': [10, 15]})
    ed = P.data['补丁'][0]['替换区修改']
    assert ed[1]['范围'] == [10, 15] and ed[1]['擦'] is True
    with pytest.raises(ProjectError, match='起要 ≤ 止'): P.apply('region_stroke_add', {'patch': 0, 'stroke': _stroke([[1, 1]]), 'frames': [9, 3]})
    with pytest.raises(ProjectError, match='不在'): P.apply('region_stroke_add', {'patch': 0, 'stroke': _stroke([[1, 1]]), 'frames': [0, N]})
    with pytest.raises(ProjectError, match='没有补丁'): P.apply('region_stroke_add', {'patch': 3, 'stroke': _stroke([[1, 1]])})
    with pytest.raises(ProjectError, match='笔画不对'): P.apply('region_stroke_add', {'patch': 0, 'stroke': {'粗': 5, '点': []}})
    assert P.apply('region_stroke_clear', {'patch': 0, 'frames': [10, 15]})['清掉'] == 1
    assert len(P.data['补丁'][0]['替换区修改']) == 1
    P.apply('region_stroke_clear', {'patch': 0})                                   # 全部：键也去掉（合成设置和没改过一样）
    assert '替换区修改' not in P.data['补丁'][0]
    with pytest.raises(ProjectError, match='没有要清的'): P.apply('region_stroke_clear', {'patch': 0})
    P.apply('undo')
    assert len(P.data['补丁'][0]['替换区修改']) == 1
    # 重新求解（solve_apply 换替换区）不碰人改的笔画
    P.apply('param_set', {'path': '补丁.0.替换区', 'value': [[60, 30, 250, 160]]})
    assert len(P.data['补丁'][0]['替换区修改']) == 1
    # 审核记录不进撤销栈
    n_undo = len(P.data['撤销']['可撤销'])
    P.apply('review_mark', {'preview_job': 'j1', 'fingerprint': 'abc'})
    assert P.data['审核']['指纹'] == 'abc' and len(P.data['撤销']['可撤销']) == n_undo


def test_compose_edits(media, tmp_path):
    _, _, _, O = media
    P = _project(media, tmp_path)
    T0, base = _frames(P)
    Q0 = T0.patches[0]
    assert Q0.inside is None and Q0.alpha_at(5) is Q0.alpha            # 没修改：走原来的路
    ry, rx = _mid(RED); gy, gx = _mid(GREEN)
    assert base[5][ry, rx, 1] < 0.05 and base[5][gy, gx, 0] < 0.05      # 补丁的红块、绿块都在
    # 整段：把红块擦出替换区（露出原片）；一段（第 10–15 帧）：把绿块擦掉
    P.apply('region_stroke_add', {'patch': 0, 'stroke': _stroke([[RED[0], ry], [RED[2], ry]], 70, True)})
    P.apply('region_stroke_add', {'patch': 0, 'stroke': _stroke([[GREEN[0], gy], [GREEN[2], gy]], 50, True), 'frames': [10, 15]})
    P.apply('region_stroke_add', {'patch': 0, 'stroke': _stroke([[30, 95], [85, 95]], 10)})      # 往左加一笔
    T, out = _frames(P)
    Q = T.patches[0]
    assert Q.inside[95, 40] and not Q.inside[ry, rx]
    for n in (0, 5, 23):
        assert np.abs(out[n][ry, rx] - O[n][ry, rx]).max() < 2e-3                 # 红块那里整段都是原片
    assert np.abs(out[12][gy, gx] - O[12][gy, gx]).max() < 2e-3                    # 第 12 帧绿块那里是原片
    assert out[3][gy, gx, 0] < 0.05 and out[20][gy, gx, 0] < 0.05                # 范围外（离开 4 帧以上）补丁照旧
    a8 = Q.alpha_at(8)[gy, gx, 0]
    assert abs(a8 - (1 - 0.6)) < 1e-5                                           # 离范围 2 帧：渐变 60%
    assert Q.alpha_max[gy, gx, 0] == 1.0                                         # 审片用全段最大
    # 替换区外、改动以外的地方逐位不变
    assert np.abs(out[5][:, 260:] - base[5][:, 260:]).max() == 0
    # 加的笔画只算补丁画面里：补丁往右挪 40（左边 0–40 没有补丁画面），往左画到 0 也只加到画面边往里一个羽化宽度
    P.apply('param_set', {'path': '补丁.0.变换', 'value': {'缩放': 1.0, '旋转': 0.0, 'tx': 40.0, 'ty': 0.0}})
    P.apply('region_stroke_add', {'patch': 0, 'stroke': _stroke([[0, 120], [85, 120]], 10)})
    Q2 = 任务(P.compose_cfg(), say=lambda s: None).patches[0]
    assert Q2.inside[120, 60] and not Q2.inside[120, 30] and not Q2.inside[120, 44]


def test_preview_job_and_review(media, tmp_path):
    from fastapi.testclient import TestClient
    from xiufu import server
    P = _project(media, tmp_path); pdir = P.dir; P.close()
    server.E = server.Engine()
    with TestClient(server.app) as cl:
        cmd = lambda name, args: cl.post('/cmd', json={'dir': pdir, 'cmd': name, 'args': args, 'source': 'Peter'}).json()

        def job(type_):
            j = cl.post('/job', json={'dir': pdir, 'type': type_, 'source': 'Peter', 'args': {}}).json()
            while j['state'] in ('queued', 'running'): j = cl.get(f"/job/{j['id']}/wait", params={'timeout': 30}).json()
            return j
        assert cl.get('/project/preview', params={'dir': pdir}).json()['预览'] is None
        j = job('preview'); assert j['state'] == 'done', j.get('error')
        info = cl.get('/project/preview', params={'dir': pdir}).json()
        pv = info['预览']
        assert pv['存在'] and pv['设置没变'] and pv['帧数'] == N and pv['任务'] == j['id']
        assert sum(1 for _ in frames(pv['文件'], W, H)) == N
        cmd('review_mark', {'preview_job': pv['任务'], 'fingerprint': pv['指纹']})
        assert cl.get('/project/preview', params={'dir': pdir}).json()['审核']['设置没变']
        # 用笔刷改了替换区：预览和审核都旧了；轮廓接口给改过的形状
        cmd('region_stroke_add', {'patch': 0, 'stroke': _stroke([[60, 95], [85, 95]], 16)})
        info = cl.get('/project/preview', params={'dir': pdir}).json()
        assert not info['预览']['设置没变'] and not info['审核']['设置没变']
        ol = cl.get('/region/outline', params={'dir': pdir, 'patch': 0, 'n': 5}).json()
        xs = [x for c in ol['内'] for x, _ in c]
        assert ol['内'] and min(xs) <= 54 and ol['外'] and ol['段'] == []
        old = pv['文件']
        j2 = job('preview'); assert j2['state'] == 'done'
        pv2 = cl.get('/project/preview', params={'dir': pdir}).json()['预览']
        assert pv2['设置没变'] and pv2['文件'] != old
        import os
        assert not os.path.exists(old)                                     # 只留最新一条
        with open(os.path.join(pdir, '缓存', '预览', '预览.json'), encoding='utf-8') as f: assert json.load(f)['任务'] == j2['id']
    for Q in server.E.projects.values(): Q.close()


def test_compose_one_matches_full(media, tmp_path):
    """界面即时看的单帧合成（按帧号跳着取）和整段合成逐像素一样（有替换区修改也一样）。"""
    P = _project(media, tmp_path)
    P.apply('region_stroke_add', {'patch': 0, 'stroke': _stroke([[RED[0], 70], [RED[2], 70]], 30, True), 'frames': [8, 14]})
    T, out = _frames(P)
    T2 = 任务(P.compose_cfg(), say=lambda s: None); T2.prepare()
    for n in (0, 9, 12, 23):
        assert np.abs(T2.compose_one(n) - out[n]).max() < 1e-6
    raw = T2.compose_one(5, raw=True)                       # 处理前：不调色（这个工程本来就不调色）→ 一样
    assert np.abs(raw - out[5]).max() < 1e-6


def test_region_follow(media, tmp_path, monkeypatch):
    """整段·跟着人动：第 5 帧画一笔，SAM（假的：每帧往右挪 2 像素）跟完，每一帧按跟出来的形状加进替换区；即时画面接口给这一帧的合成。"""
    from fastapi.testclient import TestClient
    from xiufu import server
    from test_handmask import FAKE, DX
    import stat, sys
    home = tmp_path / 'sam2'
    (home / 'venv' / 'bin').mkdir(parents=True); (home / 'sam2' / 'checkpoints').mkdir(parents=True)
    (home / 'sam2' / 'checkpoints' / 'sam2.1_hiera_base_plus.pt').write_text('假的')
    runner = home / 'fake_runner.py'; runner.write_text(FAKE.replace('{dx}', str(DX)))
    py = home / 'venv' / 'bin' / 'python'; py.write_text(f'#!/bin/sh\nexec "{sys.executable}" "{runner}" "$3"\n')
    py.chmod(py.stat().st_mode | stat.S_IEXEC); monkeypatch.setenv('XIUFU_SAM2', str(home))
    P = _project(media, tmp_path); pdir = P.dir
    r = P.apply('region_track_stroke', {'patch': 0, 'frame': 5, 'stroke': _stroke([[30, 160], [40, 160]], 10)})
    assert r['跟踪项'] == 1
    assert P.apply('region_track_stroke', {'patch': 0, 'frame': 5, 'stroke': _stroke([[44, 160]], 10)})['跟踪项'] == 1   # 同一帧同是加：同一项
    Q = 任务(P.compose_cfg(), say=lambda s: None).patches[0]
    assert Q.inside[160, 35] and not Q.tracked                       # 没跟踪：先当整段不动的用
    P.close()
    server.E = server.Engine()
    with TestClient(server.app) as cl:
        j = cl.post('/job', json={'dir': pdir, 'type': 'region_track', 'source': 'Peter', 'args': {'patch': 0, 'item': 1}}).json()
        while j['state'] in ('queued', 'running'): j = cl.get(f"/job/{j['id']}/wait", params={'timeout': 30}).json()
        assert j['state'] == 'done', j.get('error')
        P = server.E.open(pdir)
        t = P.data['补丁'][0]['替换区跟踪'][0]
        assert t['跟踪']['素材'] == '替换区1_1' and t['跟踪']['模型'] == '中'
        T = 任务(P.compose_cfg(), say=lambda s: None); Q = T.patches[0]
        assert Q.tracked
        a5, a15 = Q.alpha_at(5)[..., 0], Q.alpha_at(15)[..., 0]
        assert a5[160, 35] == 1.0 and a15[160, 35 + DX * 10] == 1.0     # 形状每帧跟着挪
        assert a5[160, 35 + DX * 10 + 8] < a15[160, 35 + DX * 10 + 8]
        r = cl.get('/frame/compose', params={'dir': pdir, 'n': 15})
        assert r.status_code == 200 and r.headers['x-rect'] == '0,0,320,180'
        ol = cl.get('/region/outline', params={'dir': pdir, 'patch': 0, 'n': 15}).json()
        assert ol['内']
        cmd = lambda name, args: cl.post('/cmd', json={'dir': pdir, 'cmd': name, 'args': args, 'source': 'Peter'}).json()
        cmd('region_track_remove', {'patch': 0, 'item': 1})
        assert '替换区跟踪' not in server.E.open(pdir).data['补丁'][0]
    for Q in server.E.projects.values(): Q.close()
