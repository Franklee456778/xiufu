"""端到端自检：覆盖 XiufuApp 界面全部板块（打补丁、导出生成素材、转深度、多色抠像、连接智能体、撤销重做）每一个按钮触发的 HTTP 接口与命令。"""
import subprocess, sys, time
import numpy as np
import pytest
from fastapi.testclient import TestClient

from xiufu import server, API, CODE_HASH


def _make_video(path, w=320, h=568, fps=24, sec=3):
    """生成一段带运动色块与绿幕背景的测试原片（含音轨）。"""
    cmd = [
        'ffmpeg', '-y', '-loglevel', 'error',
        '-f', 'lavfi', '-i', f'color=c=0x18a834:s={w}x{h}:r={fps}:d={sec}',
        '-f', 'lavfi', '-i', f'sine=frequency=440:duration={sec}',
        '-vf', (
            "drawbox=x='60+20*sin(2*PI*t)':y='120+15*cos(2*PI*t)':w=90:h=110:color=0xd8a088@1:t=fill,"
            "drawbox=x='85+20*sin(2*PI*t)':y='230+15*cos(2*PI*t)':w=50:h=90:color=0x2855b8@1:t=fill"
        ),
        '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', str(path),
    ]
    subprocess.run(cmd, check=True)


def _wait_job(client: TestClient, jid: str, timeout: float = 45.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        r = client.get(f'/job/{jid}/wait', params={'timeout': 5})
        assert r.status_code == 200, r.text
        j = r.json()
        if j['state'] == 'done':
            return j['result']
        if j['state'] == 'failed':
            raise AssertionError(f"任务 {j['type']} 失败: {j.get('error')}")
    raise TimeoutError(f'任务超时: {jid}')


def _cmd(client: TestClient, pdir: str, name: str, args: dict):
    r = client.post('/cmd', json={'dir': pdir, 'cmd': name, 'args': args, 'source': 'Peter'})
    assert r.status_code == 200, f'命令 {name} 报错 ({r.status_code}): {r.text}'
    return r.json()


@pytest.fixture
def engine():
    server.E = server.Engine()
    with TestClient(server.app) as c:
        yield c
    for P in server.E.projects.values():
        P.close()


def test_every_ui_button_and_command_end_to_end(engine, tmp_path):
    vid = tmp_path / '3场14-1镜.mp4'
    _make_video(vid, sec=4)  # 96 帧 @ 24fps (4.0s)
    pdir = str(tmp_path / '修复工程')

    if True:
        c = engine
        # 0. 健康检查与热更新指纹、环境检查按钮
        h = c.get('/health').json()
        assert h['api'] == API and h['code_hash'] == CODE_HASH
        help_cmds = {x['命令'] for x in c.get('/help').json()['命令']}
        assert {'hand_point_add', 'hand_point_clear', 'upscale_stroke_add', 'upscale_stroke_clear'} <= help_cmds
        assert c.get('/tools/ffmpeg').status_code == 200
        assert c.get('/connect/plan').status_code == 200

        # 1. 新建工程、状态、打包计划、音频重置
        r = c.post('/project/create', json={'original': str(vid), 'dir': pdir, 'source': 'Peter'})
        assert r.status_code == 200, r.text
        assert c.get('/project/get', params={'dir': pdir}).status_code == 200
        assert c.get('/project/status', params={'dir': pdir}).status_code == 200
        assert c.get('/project/pack_plan', params={'dir': pdir}).status_code == 200
        _cmd(client=c, pdir=pdir, name='audio_set', args={})

        # 2. 导出框全部按钮：画框、像素对齐、入点、出点、整条、换横竖版
        b_res = _cmd(c, pdir, 'box_add', {'orient': '竖', 'rect': [36, 50, 180]})
        box_id = b_res['导出框']
        _cmd(c, pdir, 'box_set', {'box': box_id, 'rect': [40, 48, 180]})
        _cmd(c, pdir, 'box_set', {'box': box_id, 'in_frame': 4, 'out_frame': 90})
        _cmd(c, pdir, 'box_set', {'box': box_id, 'in_frame': None, 'out_frame': None})
        _cmd(c, pdir, 'box_set', {'box': box_id, 'orient': '横'})
        _cmd(c, pdir, 'box_set', {'box': box_id, 'orient': '竖'})

        # 3. 颜色块全部按钮：
        # 3a. 矩形块 + 改色 + 打关键帧 + 删关键帧 + 整段固定 + 矩形光流跟踪
        blk1 = _cmd(c, pdir, 'block_add', {'box': box_id, 'color': '红', 'rect': [60, 120, 80, 90]})['颜色块']
        _cmd(c, pdir, 'block_set', {'block': blk1, 'color': '绿'})
        _cmd(c, pdir, 'key_set', {'block': blk1, 'frame': 0, 'rect': [60, 120, 80, 90]})
        _cmd(c, pdir, 'key_set', {'block': blk1, 'frame': 12, 'rect': [66, 124, 80, 90]})
        _cmd(c, pdir, 'key_remove', {'block': blk1, 'frame': 12})
        _cmd(c, pdir, 'block_set', {'block': blk1, 'rect': [60, 120, 80, 90]})
        tr_job = c.post('/job', json={'dir': pdir, 'type': 'track', 'source': 'Peter',
                                      'args': {'block': blk1, 'frame': 0, 'point': [100, 160]}}).json()
        _wait_job(c, tr_job['id'])

        # 3b. 选跟踪点 T（纯点选新建遮罩 -> 取遮罩图 -> 加排除点 -> 清本帧点自动移除空块）
        pt_new = _cmd(c, pdir, 'hand_point_add', {'box': box_id, 'color': '绿', 'frame': 0, 'point': [100, 165], 'neg': False})
        pt_blk = pt_new['颜色块']
        assert pt_new['新建'] is True and pt_new['正点数'] == 1
        neg_res = _cmd(c, pdir, 'hand_point_add', {'block': pt_blk, 'frame': 0, 'point': [50, 100], 'neg': True})
        assert neg_res['排除点数'] == 1
        m_resp = c.get('/block/mask', params={'dir': pdir, 'block': pt_blk, 'n': 0})
        assert m_resp.status_code == 200 and 'x-crop' in m_resp.headers
        clr_res = _cmd(c, pdir, 'hand_point_clear', {'block': pt_blk, 'frame': 0})
        assert clr_res.get('已移除空块') is True

        # 3c. 手画遮罩 P + 叠选跟踪点 + 改模型/外扩/补洞 + 删单帧提示
        st_new = _cmd(c, pdir, 'stroke_add', {
            'box': box_id, 'color': '红', 'frame': 0,
            'stroke': {'粗': 32, '擦': False, '点': [[85, 150], [115, 175]]}
        })
        h_blk = st_new['颜色块']
        _cmd(c, pdir, 'hand_point_add', {'block': h_blk, 'frame': 0, 'point': [100, 165], 'neg': False})
        _cmd(c, pdir, 'stroke_add', {
            'block': h_blk, 'frame': 20,
            'stroke': {'粗': 28, '擦': False, '点': [[90, 155], [120, 180]]}
        })
        _cmd(c, pdir, 'stroke_clear', {'block': h_blk, 'frame': 20})
        _cmd(c, pdir, 'block_set', {'block': h_blk, 'model': '中'})
        _cmd(c, pdir, 'block_set', {'block': h_blk, 'mask': {'外扩': 6, '补洞': True}})
        # 有笔画时清本帧点不会删掉该手画块
        keep_res = _cmd(c, pdir, 'hand_point_clear', {'block': h_blk, 'frame': 0})
        assert not keep_res.get('已移除空块')

        # 4. 导出生成素材（统一分段控件：自动 ≤8s / 整条 / 手动分段含重叠与不重叠）
        for params, expected_segs in [
            ({'dir': pdir, 'box': box_id, 'platform': 'Flow'}, 1),                          # 4s 自动 ≤8s -> 1 段
            ({'dir': pdir, 'box': box_id, 'platform': 'H3', 'max_sec': '0'}, 1),            # 整条 -> 1 段
            ({'dir': pdir, 'box': box_id, 'platform': 'Flow', 'cuts': '1.8'}, 2),           # 手动分段 + 留重叠 -> 2 段
            ({'dir': pdir, 'box': box_id, 'platform': 'H3', 'cuts': '1.5'}, 2),             # 手动分段不重叠 -> 1.5s + 2.5s
        ]:
            pr = c.get('/export/plan', params=params)
            assert pr.status_code == 200, pr.text
            assert len(pr.json()['段']) == expected_segs

        ex_job = c.post('/job', json={'dir': pdir, 'type': 'export', 'source': 'Peter',
                                      'args': {'box': box_id, 'platform': 'H3', 'cuts': '1.5', 'bitrate': '20M'}}).json()
        ex_res = _wait_job(c, ex_job['id'])
        assert len(ex_res['文件']) == 2

        # 5. 转深度 · 深度模糊全部按钮：取消「自动识别人头加模糊」、画笔涂模糊区、擦除、清空、手动分段时间
        _cmd(c, pdir, 'upscale_set', {'params': {'自动找脸': False}})
        up_plan1 = c.get('/upscale/plan', params={'dir': pdir})
        assert up_plan1.status_code == 200
        assert up_plan1.json()['设置']['自动找脸'] is False
        assert any('已关闭自动识别人头' in w for w in up_plan1.json()['警告'])

        s1 = _cmd(c, pdir, 'upscale_stroke_add', {'stroke': {'粗': 40, '擦': False, '点': [[80, 120], [130, 170]]}})
        assert s1['笔数'] == 1
        s2 = _cmd(c, pdir, 'upscale_stroke_add', {'stroke': {'粗': 24, '擦': True, '点': [[80, 120], [95, 135]]}})
        assert s2['笔数'] == 2
        up_plan2 = c.get('/upscale/plan', params={'dir': pdir}).json()
        assert not any('已关闭自动识别人头' in w for w in up_plan2['警告'])

        _cmd(c, pdir, 'upscale_set', {'params': {'模糊档': 6.5, '切分点': '1.5', '单段秒数': None}})
        up_plan3 = c.get('/upscale/plan', params={'dir': pdir}).json()
        assert len(up_plan3['段']) == 2

        _cmd(c, pdir, 'upscale_stroke_clear', {})
        _cmd(c, pdir, 'upscale_set', {'params': {'自动找脸': True, '单段秒数': 0, '切分点': None}})
        _cmd(c, pdir, 'upscale_set', {'params': {'路线': '原片'}})
        up_job = c.post('/job', json={'dir': pdir, 'type': 'upscale', 'source': 'Peter', 'args': {}}).json()
        _wait_job(c, up_job['id'])

        # 6. 多色抠像全部按钮：环境状态、吸管取色、单帧棋盘格实时预览（绿幕/蓝幕/吸管自选色）、整条内置抠像任务
        ks = c.get('/keying/status')
        if sys.platform == 'win32':     # Windows 版没有抠像（用户 12-15 定）：状态说不可用，吸管、预览、抠像任务都拦住并说明
            assert ks.status_code == 200 and ks.json()['可用'] is False and 'Windows' in ks.json()['问题']
            assert c.get('/keying/pick', params={'dir': pdir, 'n': 0, 'x': 10, 'y': 10}).status_code >= 400
            kj = c.post('/job', json={'dir': pdir, 'type': 'asset', 'source': 'Peter',
                                      'args': {'name': '测试抠像', 'params': {'种类': '抠像', '引擎': '内置', '幕色': '自动绿幕'}}})
            assert kj.status_code >= 400 and 'Windows' in kj.text
        else:
            assert ks.status_code == 200 and ks.json()['内置可用'] is True
            pk = c.get('/keying/pick', params={'dir': pdir, 'n': 0, 'x': 10, 'y': 10})
            assert pk.status_code == 200 and len(pk.json()['幕色']) == 3
            rgb = pk.json()['幕色']
            for scr in ('自动绿幕', '自动蓝幕', f'{rgb[0]},{rgb[1]},{rgb[2]}'):
                pv = c.get('/keying/preview', params={'dir': pdir, 'n': 0, 'screen': scr, 'low': 0.05, 'high': 0.96, 'despill': 0.97})
                assert pv.status_code == 200 and pv.headers['content-type'] == 'image/png'

            kj = c.post('/job', json={
                'dir': pdir, 'type': 'asset', 'source': 'Peter',
                'args': {'name': '测试抠像', 'params': {'种类': '抠像', '引擎': '内置', '幕色': '自动绿幕', '人物保护': False}}
            }).json()
            _wait_job(c, kj['id'])

        # 7. 补丁与替换区编辑全部按钮：导入补丁 -> 一键求解 -> 光流平滑剪辑/叠化切换 -> 停用/启用 -> 改替换区笔刷/轮廓/即时帧合成/清空 -> 跟着人动笔画增删
        pi = _cmd(c, pdir, 'patch_import', {'files': ex_res['文件']})
        p_idx = pi['补丁']
        sv_job = c.post('/job', json={'dir': pdir, 'type': 'solve', 'source': 'Peter', 'args': {'patch': p_idx}}).json()
        _wait_job(c, sv_job['id'])
        _cmd(c, pdir, 'param_set', {'path': f'补丁.{p_idx}.替换区', 'value': [[50, 100, 80, 100]]})
        _cmd(c, pdir, 'param_set', {'path': f'补丁.{p_idx}.羽化', 'value': 12})
        _cmd(c, pdir, 'param_set', {'path': f'补丁.{p_idx}.衔接', 'value': {'方式': '慢衔接', '纹理帧': 12, '形状帧': 24}})
        _cmd(c, pdir, 'param_set', {'path': f'补丁.{p_idx}.衔接', 'value': None})
        _cmd(c, pdir, 'param_set', {'path': f'补丁.{p_idx}.停用', 'value': True})
        _cmd(c, pdir, 'param_set', {'path': f'补丁.{p_idx}.停用', 'value': False})
        _cmd(c, pdir, 'region_stroke_add', {
            'patch': p_idx, 'frames': [0, 20],
            'stroke': {'粗': 24, '擦': False, '点': [[60, 110], [90, 140]]}
        })
        ol = c.get('/region/outline', params={'dir': pdir, 'patch': p_idx, 'n': 5})
        assert ol.status_code == 200, ol.text
        assert '内' in ol.json()
        fc = c.get('/frame/compose', params={'dir': pdir, 'n': 5, 'raw': 0})
        assert fc.status_code == 200 and 'x-rect' in fc.headers
        _cmd(c, pdir, 'region_stroke_clear', {'patch': p_idx, 'frames': [0, 20]})
        rt = _cmd(c, pdir, 'region_track_stroke', {
            'patch': p_idx, 'frame': 0, 'model': '中',
            'stroke': {'粗': 24, '擦': False, '点': [[70, 120], [95, 145]]}
        })
        _cmd(c, pdir, 'region_track_remove', {'patch': p_idx, 'item': rt['跟踪项']})
        assert c.get('/project/preview', params={'dir': pdir}).status_code == 200
        assert c.get('/project/samples', params={'dir': pdir}).status_code == 200

        # 8. 撤销 ⌘Z / 重做 ⇧⌘Z 与删除块、删除导出框
        _cmd(c, pdir, 'undo', {})
        _cmd(c, pdir, 'redo', {})
        _cmd(c, pdir, 'block_remove', {'block': h_blk})
        _cmd(c, pdir, 'block_remove', {'block': blk1})
        _cmd(c, pdir, 'box_remove', {'box': box_id})
