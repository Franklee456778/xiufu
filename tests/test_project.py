"""工程文件、命名、单写入者的单元测试（用 ffmpeg 现做几秒测试视频，不碰真素材）。跑：uv run pytest -q"""
import json, os, subprocess

import pytest

from xiufu import naming
from xiufu.project import ConflictError, LockedError, Project, ProjectError


def _video(path, n=24, size='320x180'):
    subprocess.run(['ffmpeg', '-v', 'error', '-y', '-f', 'lavfi', '-i', f'testsrc2=size={size}:rate=24', '-f', 'lavfi',
                    '-i', 'sine=frequency=440:sample_rate=48000', '-frames:v', str(n), '-shortest',
                    '-c:v', 'libx264', '-pix_fmt', 'yuv420p', '-c:a', 'aac', path], check=True)
    return path


@pytest.fixture
def shot(tmp_path):
    d = tmp_path / '第15镜'; d.mkdir()
    orig = _video(str(d / 'ZB_20260102_15镜.mp4'))
    p1 = _video(str(tmp_path / 'flow段1.mp4'), size='180x320')
    p2 = _video(str(tmp_path / 'flow段2.mp4'), size='180x320')
    return d, orig, p1, p2


def test_shot_from_path():
    assert naming.shot_from_path('/x/第15镜/a.mp4') == '15镜'
    assert naming.shot_from_path('/x/SDSPMXQY-07镜/左下角女士补丁/1段.mp4') == '07镜'
    assert naming.shot_from_path('/x/ZB_20260101_18镜.mp4') == '18镜'
    assert naming.shot_from_path('/x/y/clip.mp4') is None


def test_names():
    assert naming.patch_name('15镜', 1, date='20260103') == 'ZB_20260103_15镜补丁01.mp4'
    assert naming.patch_name('15镜', 3, 2, date='20260103') == 'ZB_20260103_15镜补丁03_2.mp4'
    assert naming.export_name('15镜', 1, 1, date='20260103') == 'ZB_20260103_15镜导出01_1.mp4'
    assert naming.output_name('15镜', 2, date='20260103') == 'ZB_20260103_15镜修复_V2.mp4'


def test_create_import_and_numbering(shot):
    d, orig, p1, p2 = shot
    P = Project.create(str(d / '修复工程'), orig)
    assert P.data['镜号'] == '15镜' and P.data['原片']['帧数'] == 24 and P.data['原片']['帧率'] == '24/1'
    r = P.apply('patch_import', {'files': [p1, p2], 'date': '20260103'}, 'Claude')
    assert r['文件'] == ['ZB_20260103_15镜补丁01_1.mp4', 'ZB_20260103_15镜补丁01_2.mp4']
    assert os.path.exists(p1) and os.path.exists(P.path('补丁/ZB_20260103_15镜补丁01_1.mp4'))   # 原文件不动
    r = P.apply('patch_import', {'files': [p1], 'date': '20260103'}, 'Claude')
    assert r['文件'] == ['ZB_20260103_15镜补丁02.mp4']
    P.apply('undo', {}, 'Claude')                       # 撤销第二个补丁，但号不回收
    r = P.apply('patch_import', {'files': [p1], 'date': '20260103'}, 'Claude')
    assert r['文件'] == ['ZB_20260103_15镜补丁03.mp4']
    hist = P.history()
    assert [h['命令'] for h in hist] == ['create', 'patch_import', 'patch_import', 'undo', 'patch_import']
    assert hist[1]['来源'] == 'Claude'


def test_conflict_and_guard(shot):
    d, orig, p1, _ = shot
    P = Project.create(str(d / '修复工程'), orig)
    P.apply('patch_import', {'files': [p1]})
    rev = P.rev
    P.apply('param_set', {'path': '补丁.0.替换区', 'value': [[10, 10, 50, 50]]}, 'Codex', base_rev=rev)
    with pytest.raises(ConflictError):                  # 拿着旧版本号再改：拒绝
        P.apply('param_set', {'path': '补丁.0.羽化', 'value': 8}, 'Claude', base_rev=rev)
    with pytest.raises(ProjectError):
        P.apply('param_set', {'path': '成片', 'value': []})
    with pytest.raises(ProjectError):
        P.apply('param_set', {'path': '补丁.0.段.0.文件', 'value': 'x.mp4'})
    P.apply('param_set', {'path': '补丁.0.段.0.起点', 'value': 3})
    assert P.get('补丁.0.段.0.起点') == 3


def test_single_writer_lock(shot):
    d, orig, _, _ = shot
    P = Project.create(str(d / '修复工程'), orig)
    with pytest.raises(LockedError):
        Project(P.dir)
    P.close()
    Project(P.dir).close()


def test_problems_before_render(shot):
    d, orig, p1, _ = shot
    P = Project.create(str(d / '修复工程'), orig)
    P.apply('patch_import', {'files': [p1]})
    pr = P.problems()
    assert any('空间映射' in s for s in pr) and any('起点' in s for s in pr) and any('替换区' in s for s in pr)
    with pytest.raises(ProjectError):
        P.compose_cfg()


def test_move_and_pack(shot, tmp_path):
    """搬家：原片换了地方，按相对路径找回；打包交接：工程外的东西拷进来，整个文件夹挪走照样能用。"""
    import shutil
    d, orig, p1, _ = shot
    P = Project.create(str(d / '修复工程'), orig)
    assert P.data['原片']['相对'] == '../ZB_20260102_15镜.mp4'
    P.apply('patch_import', {'files': [p1]})
    P.close()
    moved = tmp_path / '别的硬盘' / '第15镜'; moved.parent.mkdir()
    shutil.move(str(d), str(moved))                                       # 整个镜头文件夹（原片 + 工程）搬走
    Q = Project(str(moved / '修复工程'))
    assert Q.data['原片']['文件'] == str(moved / 'ZB_20260102_15镜.mp4') and Q.relocated and not Q.missing()
    plan = Q.pack_plan()
    assert [m['何处'] for m in plan] == ['原片'] and plan[0]['到'] == '原片/ZB_20260102_15镜.mp4'
    os.makedirs(Q.path('原片')); shutil.copy2(plan[0]['源'], Q.path(plan[0]['到']))
    Q.apply('pack_apply', {'moves': plan})
    assert Q.pack_plan() == []                                            # 都在工程里了
    Q.close()
    alone = tmp_path / '同事的电脑' / '修复工程'; alone.parent.mkdir()
    shutil.move(str(moved / '修复工程'), str(alone))                      # 只拷工程文件夹
    R = Project(str(alone))
    assert R.data['原片']['文件'] == str(alone / '原片' / 'ZB_20260102_15镜.mp4') and not R.missing()
