"""核对用：旧设置单 → 新工程（临时目录）→ 新引擎出整条。用法：python run_shot.py 设置单.py 工程目录 输出文件"""
import sys
from xiufu.settings_import import import_settings
from xiufu.compose import 任务

settings, proj, out = sys.argv[1:4]
P = import_settings(settings, proj, source='核对', date='20260103')
r = 任务(P.compose_cfg()).run('full', out=out)
print('done', r['out'])
