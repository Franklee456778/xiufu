"""M1：导出框、颜色块、撤销重做、导出生成素材、代理、取帧的单元测试（用 ffmpeg 现做测试视频，不碰真素材）。跑：uv run pytest -q"""
import json, os, subprocess, sys, time

import numpy as np, cv2
import pytest

from xiufu import boxes
from xiufu.compose import frames
from xiufu.export import sha256
from xiufu.frames import grab
from xiufu.project import ConflictError, Project, ProjectError


def _video(path, size, n, fps='24', audio=None, codec='libx264'):
    cmd = ['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=size={size}:rate={fps}']
    if audio: cmd += ['-f', 'lavfi', '-i', audio]
    cmd += ['-frames:v', str(n), '-c:v', codec, '-preset', 'ultrafast', '-pix_fmt', 'yuv420p',
            '-color_primaries', 'bt709', '-color_trc', 'bt709', '-colorspace', 'bt709', '-color_range', 'tv']
    if audio: cmd += ['-c:a', 'pcm_s16le', '-shortest'] if path.endswith('.mov') else ['-c:a', 'aac', '-b:a', '320k', '-shortest']
    subprocess.run(cmd + [path], check=True)
    return path


BEEP = "aevalsrc='if(between(t\\,9\\,9.05)\\,0.8*sin(2*PI*1000*t)\\,0)':s=48000:d=15"


@pytest.fixture(scope='module')
def orig15(tmp_path_factory):
    """15 秒 24fps 2560×1440 原片（大于 1080，横框要缩小、竖框要放大），音轨在第 9.00 秒有一声「嘀」。"""
    d = tmp_path_factory.mktemp('第15镜')
    return _video(str(d / 'ZB_20260102_15镜.mov'), '2560x1440', 360, audio=BEEP)


def _proj(tmp_path, orig):
    P = Project.create(str(tmp_path / '修复工程'), orig)
    P.apply('param_set', {'path': '导出设置.预设', 'value': 'ultrafast'})     # 测试只求快；默认 medium
    return P


def _ffprobe(path):
    return json.loads(subprocess.run(['ffprobe', '-v', 'error', '-count_packets', '-show_entries',
                                      'stream=codec_name,profile,codec_tag_string,width,height,pix_fmt,r_frame_rate,color_range,'
                                      'color_space,color_transfer,color_primaries,nb_read_packets,sample_rate,duration,bit_rate,codec_type'
                                      ':format=duration', '-of', 'json', path], capture_output=True, text=True, check=True).stdout)


def _audio(path):
    b = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-map', '0:a:0', '-ac', '1', '-f', 'f32le', '-'],
                       capture_output=True, check=True).stdout
    return np.frombuffer(b, np.float32)


def _luma(a): return a @ np.float32([0.2126, 0.7152, 0.0722])


# ---------- 几何规则 ----------
def test_seg_plan():
    sp = boxes.seg_plan
    assert sp(0, 360, '24/1', 'H3') == [[0, 360]]
    assert sp(0, 768, '24/1', 'SD2.5') == [[0, 768]]                        # H3 与 SD2.5 默认整条
    assert sp(0, 360, '24/1', 'Flow') == [[0, 192], [144, 336], [288, 360]] # Flow 默认 ≤8 秒（重叠 2 秒）
    assert sp(0, 192, '24/1', 'Flow') == [[0, 192]]                         # 正好 8 秒：一段
    assert sp(0, 193, '24/1', 'Flow') == [[0, 192], [144, 193]]             # 8.04 秒：两段
    # 手动切分时间点：14 秒（336 帧 @24fps）输入 6 秒 → H3/SD2.5 第 1 段 6 秒（0–144）、第 2 段 8 秒（144–336）
    assert sp(0, 336, '24/1', 'H3', cuts='6') == [[0, 144], [144, 336]]
    assert sp(0, 336, '24/1', 'SD2.5', cuts='6') == [[0, 144], [144, 336]]
    assert sp(0, 480, '24/1', 'SD2.5', cuts='6, 14') == [[0, 144], [144, 336], [336, 480]]
    # Flow 下手动填 6 秒：自动向短段一侧补齐 2 秒平滑剪辑重叠（两段均 ≤8 秒且含 2 秒重叠 144–192）
    assert sp(0, 336, '24/1', 'Flow', cuts='6') == [[0, 192], [144, 336]]
    assert sp(0, 480, '24/1', 'Flow', cuts='6, 14') == [[0, 192], [144, 336], [288, 480]]
    assert sp(0, 600, '24/1', 'Flow', max_sec=0) == [[0, 600]]              # 整条不切
    assert sp(0, 360, '24/1', 'Flow', max_sec=10) == [[0, 240], [192, 360]]
    with pytest.raises(ValueError): sp(0, 100, '24/1', 'Flow', max_sec=0.5)
    with pytest.raises(ValueError): sp(0, 100, '24/1', 'H3', cuts='99')
    with pytest.raises(ValueError): sp(0, 10, '24/1', 'Veo')
    with pytest.raises(ValueError): sp(5, 5, '24/1', 'H3')


def test_recognize_procrustes_edge_alignment():
    """ECC 存在轻微错切时，to_original 4 自由度相似变换投影保持画幅中心与边缘对齐，不会绕 (0,0) 把边缘偏出 1–4 像素。"""
    from xiufu import recognize
    rec = {'变换': {'缩放': 0.5, '旋转': 0.0, 'tx': 499.75, 'ty': 99.75}, '输出尺寸': [1080, 1920]}
    Ape = np.array([[1.0, 0.002, -0.002 * 960.0], [0.0, 1.0, 0.0]])
    tf, _ = recognize.to_original(Ape, rec, 1080, 1920)
    a = np.deg2rad(tf['旋转']); c, s = tf['缩放'] * np.cos(a), tf['缩放'] * np.sin(a)
    cx, cy = 539.5, 959.5
    ox, oy = c * cx - s * cy + tf['tx'], s * cx + c * cy + tf['ty']
    assert abs(ox - (499.75 + 0.5 * cx)) < 0.01 and abs(oy - (99.75 + 0.5 * cy)) < 0.01


def test_norm_box_and_scale():
    nb = boxes.norm_box
    assert nb('竖', [100, 50, 1000], 3840, 2160) == [100, 50, 999, 1776]   # 宽取 9 的倍数，高 = 宽 / 9 × 16
    assert nb('竖', [0, 0, 5000], 3840, 2160) == [0, 0, 1215, 2160]        # 放不下就缩到最大
    assert nb('竖', [3800, 0, 900], 3840, 2160) == [2940, 0, 900, 1600]    # 超出画面推回来
    assert nb('横', [0, 0, 5000], 1080, 1920) == [0, 0, 1072, 603]
    for o, W, H in (('竖', 3840, 2160), ('横', 1080, 1920), ('横', 7680, 4320)):
        x, y, w, h = nb(o, [10, 10, 777], W, H)
        assert w * boxes.OUT[o][1] == h * boxes.OUT[o][0]                    # 比例严格：横竖缩放倍数完全一样
    r = boxes.reorient([100, 50, 999, 1776], '横', 3840, 2160)
    assert r[2] * 9 == r[3] * 16 and r[0] >= 0 and r[1] + r[3] <= 2160
    t = boxes.export_transform([100, 200, 1215, 2160], '竖')
    assert t['缩放'] == 1.125 and t['tx'] == 100 + 0.0625 and t['ty'] == 200 + 0.0625
    with pytest.raises(ValueError): nb('方', [0, 0, 100], 100, 100)


def test_block_interp_and_paint():
    blk = {'关键帧': [{'帧': 20, '框': [10, 20, 30, 40]}, {'帧': 10, '框': [0, 0, 10, 10]}]}
    assert boxes.block_rect(blk, 15) == [5, 10, 20, 25]
    assert boxes.block_rect(blk, 0) == [0, 0, 10, 10] and boxes.block_rect(blk, 99) == [10, 20, 30, 40]
    assert boxes.block_rect({'关键帧': [{'帧': None, '框': [1, 2, 3, 4]}]}, 7) == [1, 2, 3, 4]
    box = [100, 200, 540, 960]                                               # 竖框，导出像素 = 原片像素 × 2
    assert boxes.painted([100, 200, 10, 10], box, '竖') == [0, 0, 20, 20]
    assert boxes.painted([90, 200, 20, 20], box, '竖') == [0, 0, 20, 40]     # 伸出框外的部分不涂
    assert boxes.painted([100.3, 200, 10, 10], box, '竖') == [1, 0, 21, 20]  # 像素中心不在块里的不涂（不外扩）
    assert boxes.painted([0, 0, 50, 50], box, '竖') is None


# ---------- 工程命令 ----------
def test_box_block_commands(tmp_path, orig15):
    P = _proj(tmp_path, orig15)
    r = P.apply('box_add', {'orient': '竖', 'rect': [1000, 100, 600]}, 'Peter')
    assert r['导出框'] == 1 and r['框'] == [1000, 100, 603, 1072] and r['放大倍数'] == round(1080 / 603, 4)
    r2 = P.apply('box_add', {'orient': '横', 'rect': [0, 0, 9999]}, 'Claude')
    assert r2['框'] == [0, 0, 2560, 1440]
    b = P.apply('block_add', {'box': 1, 'color': '红', 'rect': [1100, 300, 80, 120]})['颜色块']
    P.apply('block_add', {'box': 2, 'color': '绿', 'rect': [10, 10, 50, 50]})
    P.apply('key_set', {'block': b, 'frame': 10})                             # 「打关键帧」：用当前位置
    P.apply('key_set', {'block': b, 'frame': 100, 'rect': [1200, 400, 80, 120]})
    c = P.get('导出框')[0]['颜色块'][0]
    assert [k['帧'] for k in c['关键帧']] == [10, 100] and c['关键帧'][0]['框'] == [1100, 300, 80, 120]
    assert boxes.block_rect(c, 55) == [1150, 350, 80, 120]
    P.apply('key_remove', {'block': b, 'frame': 100})
    P.apply('key_remove', {'block': b, 'frame': 10})                          # 删光：整段固定在最后那个位置
    assert P.get('导出框')[0]['颜色块'][0]['关键帧'] == [{'帧': None, '框': [1100, 300, 80, 120]}]
    P.apply('box_set', {'box': 1, 'in_frame': 24, 'out_frame': 300})
    with pytest.raises(ProjectError): P.apply('box_set', {'box': 1, 'out_frame': 10})   # 出点在入点前
    with pytest.raises(ProjectError): P.apply('box_set', {'box': 1, 'in_frame': 360})   # 超出原片
    P.apply('box_set', {'box': 1, 'in_frame': None, 'out_frame': None})
    P.apply('box_set', {'box': 1, 'orient': '横'})
    bx = P.get('导出框')[0]
    assert bx['方向'] == '横' and bx['框'][2] * 9 == bx['框'][3] * 16
    with pytest.raises(ProjectError): P.apply('block_add', {'box': 1, 'color': '蓝', 'rect': [0, 0, 5, 5]})
    with pytest.raises(ProjectError): P.apply('param_set', {'path': '导出框.0.框', 'value': [0, 0, 1, 1]})
    with pytest.raises(ProjectError): P.apply('box_set', {'box': 1, 'color': '红'})
    P.apply('box_remove', {'box': 1})
    r = P.apply('box_add', {'orient': '竖', 'rect': [0, 0, 90]})
    assert r['导出框'] == 3                                                    # 删掉的编号不再用
    rev = P.rev
    P.apply('box_set', {'box': 3, 'name': '左边'}, 'Codex', base_rev=rev)
    with pytest.raises(ConflictError):
        P.apply('box_set', {'box': 3, 'name': '右边'}, 'Peter', base_rev=rev)
    hist = P.history(50)
    assert hist[-1]['来源'] == 'Codex' and hist[-1]['命令'] == 'box_set'
    st = P.status()
    assert [b['编号'] for b in st['导出框']] == [2, 3] and st['导出框'][0]['颜色块'][0]['颜色'] == '绿'


def test_undo_redo_multilevel(tmp_path, orig15):
    P = _proj(tmp_path, orig15)
    P.apply('box_add', {'orient': '竖', 'rect': [0, 0, 900]})
    P.apply('block_add', {'box': 1, 'color': '黑', 'rect': [10, 10, 20, 20]})
    P.apply('box_set', {'box': 1, 'rect': [100, 0, 900]})
    snap = lambda: json.dumps(P.get('导出框'), ensure_ascii=False)
    s3 = snap()
    P.apply('undo'); s2 = snap()
    assert P.get('导出框')[0]['框'][0] == 0
    P.apply('undo'); assert P.get('导出框')[0]['颜色块'] == []
    P.apply('undo'); assert P.get('导出框') == []                             # 连续撤销（M0 的 undo 第二次会撤掉撤销本身）
    P.apply('redo'); P.apply('redo'); assert snap() == s2
    P.apply('redo'); assert snap() == s3
    with pytest.raises(ProjectError): P.apply('redo')
    P.apply('undo'); P.apply('box_add', {'orient': '横', 'rect': [0, 0, 160]})
    with pytest.raises(ProjectError): P.apply('redo')                       # 撤销后又改了别的：不能再重做
    # 编号、导出档案不随撤销回退
    P.apply('export_record', {'record': {'编号': 1, '段': [{'文件': '导出/x.mp4'}]}})
    P.apply('undo')
    assert P.get('导出档案')[0]['编号'] == 1 and P.get('计数.导出框') == 2 and len(P.get('导出框')) == 1
    assert [h['命令'] for h in P.history(3)] == ['box_add', 'export_record', 'undo']


def test_upgrade_format1(tmp_path, orig15):
    P = Project.create(str(tmp_path / '修复工程'), orig15)
    P.apply('param_set', {'path': '工作区', 'value': [0, 0, 100, 100]})
    P.close()
    old = json.load(open(P.file, encoding='utf-8'))                           # 改成 M0 的格式 1
    for k in ('导出框', '导出档案', '导出设置', '音频起点', '撤销'): old.pop(k)
    for k in ('导出框', '颜色块'): old['计数'].pop(k)
    old['格式'] = 1
    json.dump(old, open(P.file, 'w', encoding='utf-8'), ensure_ascii=False)
    for v in os.listdir(os.path.join(P.dir, '历史')):
        json.dump(old, open(os.path.join(P.dir, '历史', v), 'w', encoding='utf-8'), ensure_ascii=False)
    os.rmdir(os.path.join(P.dir, '导出'))
    Q = Project(P.dir)
    assert Q.data['格式'] == 2 and Q.get('导出框') == [] and os.path.isdir(os.path.join(Q.dir, '导出'))
    Q.apply('box_add', {'orient': '竖', 'rect': [0, 0, 90]})
    Q.apply('undo')                                                           # 撤回到格式 1 的快照也能用
    assert Q.get('导出框') == [] and Q.data['格式'] == 2 and Q.get('计数.导出框') == 1


def test_audio_set(tmp_path, orig15):
    P = _proj(tmp_path, orig15)
    with pytest.raises(ProjectError): P.apply('audio_set', {'file': str(tmp_path / '没有.wav')})
    silent = _video(str(tmp_path / '无声.mp4'), '64x64', 5)
    with pytest.raises(ProjectError): P.apply('audio_set', {'file': silent})
    r = P.apply('audio_set', {'file': orig15, 'start': 1.5})          # 给视频：只把音轨提出来存进 工程/音频/（用户 10-20）
    assert P.get('音频') == r['从视频提取'] and r['从视频提取'].startswith(P.path('音频')) and P.get('音频起点') == 1.5
    P.apply('audio_set', {})
    assert P.get('音频') is None


# ---------- 取帧 ----------
def test_grab_matches_full_decode(tmp_path):
    v = _video(str(tmp_path / 'b.mp4'), '320x180', 60)        # libx264 默认有 B 帧
    allf = list(frames(v, 320, 180))
    for n in (0, 1, 5, 23, 37, 59):
        assert np.array_equal(grab(v, n, 320, 180, '24/1'), allf[n]), n
    assert np.array_equal(grab(v, 31, 320, 180, '24/1', crop=(10, 20, 64, 32)), list(frames(v, 320, 180, crop=(10, 20, 64, 32)))[31])


# ---------- 导出（端到端，worker 用的同一个函数） ----------
def _export(P, box, platform, **kw):
    from xiufu import export
    a = export.job_args(P, box, platform, kw.get('in_frame'), kw.get('out_frame'), kw.get('bitrate'),
                        kw.get('max_sec'), kw.get('cuts'))
    outs = [os.path.join(P.dir, '导出', f'.t_{platform}_{k}.mp4') for k in range(len(a['段']))]
    r = export.run(a, outs, say=lambda s: None)
    return a, r


def _reference(orig, W, H, n, box, orient, blocks):
    """测试自己按定义重算：原片第 n 帧 → 裁框 → 缩放 → 涂颜色块。"""
    f = grab(orig, n, W, H, '24/1')
    x, y, w, h = box; OW, OH = boxes.OUT[orient]
    img = cv2.resize(f[y:y + h, x:x + w], (OW, OH), interpolation=cv2.INTER_AREA if w > OW else cv2.INTER_CUBIC)
    for c in blocks:
        r = boxes.painted(boxes.block_rect(c, n), box, orient)
        if r: img[r[1]:r[3], r[0]:r[2]] = np.float32(boxes.COLORS[c['颜色']]) / 255
    return np.clip(img, 0, 1)


def test_export_flow_end_to_end(tmp_path, orig15):
    P = _proj(tmp_path, orig15)
    box = P.apply('box_add', {'orient': '竖', 'rect': [700, 200, 630]})['框']      # 630×1120 → 1080×1920，放大
    b1 = P.apply('block_add', {'box': 1, 'color': '绿', 'rect': [800, 400, 100, 150]})['颜色块']
    P.apply('key_set', {'block': b1, 'frame': 0})
    P.apply('key_set', {'block': b1, 'frame': 300, 'rect': [1100, 900, 100, 150]})
    P.apply('block_add', {'box': 1, 'color': '红', 'rect': [720, 1100, 200, 100]})
    a, r = _export(P, 1, 'Flow', max_sec=10)
    assert a['段'] == [[0, 240], [192, 360]] and a['警告'] == []
    s1, s2 = r['段']
    blocks = P.get('导出框')[0]['颜色块']
    for s, (sa, sb) in zip(r['段'], a['段']):
        j = _ffprobe(s['文件']); v = [x for x in j['streams'] if x['codec_type'] == 'video'][0]
        au = [x for x in j['streams'] if x['codec_type'] == 'audio'][0]
        assert (v['codec_name'], v['profile'], v['codec_tag_string'], v['pix_fmt']) == ('hevc', 'Main 10', 'hvc1', 'yuv420p10le')
        assert (v['width'], v['height'], v['r_frame_rate'], int(v['nb_read_packets'])) == (1080, 1920, '24/1', sb - sa)
        assert (v['color_primaries'], v['color_transfer'], v['color_space'], v['color_range']) == ('bt709', 'bt709', 'bt709', 'tv')
        assert au['codec_name'] == 'aac' and au['sample_rate'] == '48000'
        assert abs(float(au['duration']) - (sb - sa) / 24) < 0.03
        assert s['sha256'] == sha256(s['文件']) and s['帧数'] == sb - sa
    # 「嘀」在原片第 9.00 秒：第 1 段里在 9.00 秒，第 2 段（从 8 秒开始）里在 1.00 秒
    for s, t in ((s1, 9.0), (s2, 1.0)):
        x = _audio(s['文件'])
        assert abs(np.argmax(np.abs(x) > 0.2) / 48000 - t) < 0.003, s['文件']
    # 段间重叠 48 帧：两段同一原片帧的画面一样（同一份输入，只差编码）
    d1, d2 = list(frames(s1['文件'], 1080, 1920, start=192, count=48)), list(frames(s2['文件'], 1080, 1920, count=48))
    for k in (0, 20, 47):
        assert np.abs(d1[k] - d2[k]).mean() < 0.004
    # 画面是对的那一帧、颜色块在对的位置：和测试自己重算的参考图比；颜色块边缘按亮度（全分辨率）比，错 1 像素就过不了
    for n, s, i in ((100, s1, 100), (250, s2, 250 - 192)):
        dec = list(frames(s['文件'], 1080, 1920, start=i, count=1))[0]
        ref = _reference(orig15, 2560, 1440, n, box, '竖', blocks)
        wrong = _reference(orig15, 2560, 1440, n + 1, box, '竖', blocks)
        assert np.abs(dec - ref).mean() < min(0.01, np.abs(dec - wrong).mean())
        for c in blocks:
            x0, y0, x1, y1 = boxes.painted(boxes.block_rect(c, n), box, '竖')
            band = lambda im, dx=0: np.concatenate([_luma(im[y0:y1, x0 - 2 + dx:x0 + 2 + dx]).ravel(),
                                                     _luma(im[y0 - 2:y0 + 2, x0 + dx:x1 + dx]).ravel()])
            assert np.abs(band(dec) - band(ref)).max() < 0.12
            assert np.abs(band(dec) - band(ref)).mean() < np.abs(band(dec) - band(np.roll(ref, 1, axis=1))).mean()
            inner = dec[y0 + 3:y1 - 3, x0 + 3:x1 - 3].reshape(-1, 3).mean(0)
            assert np.abs(inner - np.float32(boxes.COLORS[c['颜色']]) / 255).max() < 0.02
    # 涂色记录：不动的块一条，跟着走的块逐帧，覆盖 0–359
    pr = r['涂色']
    assert len(pr[str(blocks[1]['编号'])]) == 1 and pr[str(blocks[1]['编号'])][0]['帧'] == [0, 359]
    moving = pr[str(b1)]
    assert moving[0]['帧'][0] == 0 and moving[-1]['帧'][1] == 359 and len(moving) > 100
    assert all(m['帧'][0] == p['帧'][1] + 1 for p, m in zip(moving, moving[1:]))


def test_export_h3_downscale_no_audio_and_inout(tmp_path):
    d = tmp_path / '第07镜'; d.mkdir()
    orig = _video(str(d / '原片.mp4'), '2560x1440', 48)
    P = _proj(tmp_path, orig)
    P.apply('box_add', {'orient': '横', 'rect': [0, 0, 2560]})
    P.apply('box_set', {'box': 1, 'in_frame': 5, 'out_frame': 40})
    from xiufu import export
    pl = export.plan(P, 1, 'H3')
    assert pl['段'] == [{'段': 1, '起帧': 5, '止帧': 40, '帧数': 36, '起秒': round(5 / 24, 4), '时长': 1.5, '平台时长': 1.5}]
    assert any('无声' in w for w in pl['警告']) and any('没有颜色块' in w for w in pl['警告'])
    a, r = _export(P, 1, 'H3')
    j = _ffprobe(r['段'][0]['文件'])
    assert [s['codec_type'] for s in j['streams']] == ['video']
    v = j['streams'][0]
    assert (v['width'], v['height'], int(v['nb_read_packets'])) == (1920, 1080, 36)
    dec = list(frames(r['段'][0]['文件'], 1920, 1080, start=10, count=1))[0]
    ref = _reference(orig, 2560, 1440, 15, [0, 0, 2560, 1440], '横', [])
    assert np.abs(dec - ref).mean() < 0.01


# ---------- 引擎服务：导出任务、事件推送、代理 ----------
@pytest.fixture
def engine():
    from fastapi.testclient import TestClient
    from xiufu import server
    server.E = server.Engine()
    with TestClient(server.app) as c:
        yield c
    for P in server.E.projects.values(): P.close()


def _wait(c, jid, timeout=300):
    end = time.time() + timeout
    while time.time() < end:
        j = c.get(f'/job/{jid}/wait', params={'timeout': 5}).json()
        if j['state'] not in ('queued', 'running'): return j
    raise TimeoutError(jid)


def test_server_export_job_events_and_naming(engine, tmp_path, orig15):
    c = engine
    st = c.post('/project/create', json={'original': orig15, 'dir': str(tmp_path / '修复工程'), 'source': 'Peter'}).json()
    pdir = st['工程']
    c.post('/cmd', json={'dir': pdir, 'cmd': 'param_set', 'args': {'path': '导出设置.预设', 'value': 'ultrafast'}})
    with c.websocket_connect('/events') as ws:
        c.post('/cmd', json={'dir': pdir, 'cmd': 'box_add', 'args': {'orient': '竖', 'rect': [0, 0, 405]}, 'source': 'Claude'})
        ev = ws.receive_json()
        assert ev['type'] == 'project' and ev['cmd'] == 'box_add' and ev['source'] == 'Claude' and ev['dir'] == pdir
        # 任务事件：type 是 job，任务种类在 job_type（界面靠它认出「导出完成」「代理完成」）
        jid = c.post('/job', json={'dir': pdir, 'type': 'export', 'args': {'box': 1, 'platform': 'H3', 'out_frame': 11}}).json()['id']
        seen = []
        while not any(e.get('state') == 'done' for e in seen):
            e = ws.receive_json()
            if e['type'] == 'job': assert e['id'] == jid and e['job_type'] == 'export'; seen.append(e)
            else: assert e['type'] in ('progress', 'project')
        assert [e['state'] for e in seen][0] == 'queued'
    plan = c.get('/export/plan', params={'dir': pdir, 'box': 1, 'platform': 'Flow', 'out_frame': 299}).json()
    assert [(s['起帧'], s['止帧']) for s in plan['段']] == [(0, 191), (144, 299)]
    bad = c.post('/job', json={'dir': pdir, 'type': 'export', 'args': {'box': 9, 'platform': 'Flow'}})
    assert bad.status_code == 400 and '没有编号 9' in bad.json()['detail']
    j = c.post('/job', json={'dir': pdir, 'type': 'export', 'args': {'box': 1, 'platform': 'Flow', 'out_frame': 299}}).json()
    j = _wait(c, j['id'])
    assert j['state'] == 'done', j
    today = time.strftime('%Y%m%d')
    names = [os.path.basename(f) for f in j['result']['文件']]
    assert names == [f'ZB_{today}_15镜导出02_1.mp4', f'ZB_{today}_15镜导出02_2.mp4']
    j2 = _wait(c, c.post('/job', json={'dir': pdir, 'type': 'export', 'args': {'box': 1, 'platform': 'H3', 'in_frame': 0,
                                                                               'out_frame': 23}}).json()['id'])
    assert os.path.basename(j2['result']['文件'][0]) == f'ZB_{today}_15镜导出03.mp4'
    rec = c.get('/project/get', params={'dir': pdir, 'path': '导出档案'}).json()['value'][1:]
    assert [r['编号'] for r in rec] == [2, 3] and rec[0]['平台'] == 'Flow' and rec[0]['来源'] == 'Peter'
    assert rec[0]['变换'] == boxes.export_transform([0, 0, 405, 720], '竖') and rec[0]['段'][1]['起帧'] == 144
    assert rec[0]['段'][1]['音频']['起秒'] == 6.0 and rec[0]['音频']['来源'] == '原片'
    assert not [f for f in os.listdir(os.path.join(pdir, '导出')) if f.startswith('.tmp')]
    png = c.get('/frame', params={'dir': pdir, 'layer': 'export', 'n': 200, 'patch': 2, 'seg': 1, 'max_side': 0})
    assert png.status_code == 200 and cv2.imdecode(np.frombuffer(png.content, np.uint8), 1).shape == (1920, 1080, 3)


def test_proxy_8k_to_4k(engine, tmp_path):
    c = engine
    d = tmp_path / '第08镜'; d.mkdir()
    orig = _video(str(d / '8K原片.mp4'), '7680x4320', 12, codec='libx265')
    pdir = c.post('/project/create', json={'original': orig, 'dir': str(tmp_path / '修复工程')}).json()['工程']
    assert c.get('/project/proxy', params={'dir': pdir}).json()['状态'] == '没有'
    j = _wait(c, c.post('/job', json={'dir': pdir, 'type': 'proxy'}).json()['id'])
    assert j['state'] == 'done', j
    st = c.get('/project/proxy', params={'dir': pdir}).json()
    assert st['状态'] == '有' and (st['宽'], st['高'], st['帧数']) == (3840, 2160, 12)
    v = _ffprobe(st['文件'])['streams'][0]
    if sys.platform == 'win32':     # Windows 没有苹果 ProRes 编码器：H.264 全 I 帧
        assert (v['codec_name'], v['pix_fmt'], int(v['nb_read_packets'])) == ('h264', 'yuv420p', 12) and st['文件'].endswith('.mp4')
    else:
        assert (v['codec_name'], v['profile'], v['pix_fmt'], int(v['nb_read_packets'])) == ('prores', 'Proxy', 'yuv422p10le', 12)
    assert (v['color_primaries'], v['color_transfer'], v['color_space'], v['color_range']) == ('bt709', 'bt709', 'bt709', 'tv')
    snd = _video(str(tmp_path / 'snd.mov'), '64x64', 12, audio='sine=frequency=440:sample_rate=48000:d=1')
    r = c.post('/cmd', json={'dir': pdir, 'cmd': 'audio_set', 'args': {'file': snd, 'start': 0.25}})
    assert r.status_code == 200
    assert c.get('/project/proxy', params={'dir': pdir}).json()['状态'] == '过期'
