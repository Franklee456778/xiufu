"""M0 验收：只通过 MCP（和 Claude Code / Codex 用的同一个 xiufu mcp）从原片开始做完第18镜，成片要和交付片逐字节相同。

流程和新镜头一样：新建工程 → 导入两段补丁（自动改名）→ 测量（自动填起点、变换）→ 设参数 → 样张 → 看差分图 → 出整条。
为了能逐字节比，参数照抄第18镜设置单（变换也用设置单里那组手抄的数，测量值只拿来核对）。
用法：XIUFU_S18=第18镜文件夹 .venv/bin/python tests/mcp_acceptance.py 临时目录
"""
import asyncio, glob, hashlib, json, os, subprocess, sys

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
S18 = os.environ.get('XIUFU_S18') or sys.exit('先设环境变量 XIUFU_S18 = 第18镜文件夹（里面有 工具/设置单.py 和 成品/）')
DELIVERED_MD5 = '0c918d750499fdc7e3e2b134b1115d54'   # 成品/ 里交付片的视频数据


def check(ok, msg):
    print(('✓ ' if ok else '✗ ') + msg, flush=True)
    if not ok: raise SystemExit(1)


async def main(tmp):
    proj = os.path.join(tmp, '第18镜修复工程')
    params = StdioServerParameters(command=os.path.join(ROOT, '.venv/bin/xiufu'), args=['mcp'], env={'XIUFU_SOURCE': 'Claude'})
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()

            async def call(tool, **args):
                res = await s.call_tool(tool, args)
                for c in res.content:
                    if c.type == 'image': return c
                sc = getattr(res, 'structured_content', None)
                d = sc if sc is not None else json.loads(res.content[0].text)
                d = d.get('result', d) if isinstance(d, dict) and set(d) == {'result'} else d
                if isinstance(d, dict) and d.get('error') and 'state' not in d: raise SystemExit(f'✗ {tool}: {d["error"]}')
                return d

            async def wait(job):
                while True:
                    j = await call('job_wait', job=job['id'], timeout=900)
                    if j['state'] not in ('queued', 'running'): break
                check(j['state'] == 'done', f'任务 {j["type"]} {j["state"]} {j.get("error") or ""}')
                return j

            tools = [t.name for t in (await s.list_tools()).tools]
            print('工具：', ', '.join(tools))
            st = await call('project_create', original=(glob.glob(f'{S18}/ZB_*_18镜.mp4') or [f'{S18}/没找到 ZB_日期_18镜.mp4'])[0], dir=proj)
            check(st['镜号'] == '18镜' and st['原片']['帧数'] == 409, f'新建工程：镜号 {st["镜号"]}，{st["原片"]["帧数"]} 帧')
            r1 = await call('patch_import', project=proj, files=[f'{S18}/补丁素材/主唱1段补丁.mp4', f'{S18}/补丁素材/主唱2段补丁.mp4'],
                            name='主唱')
            check(all(f.endswith(('18镜补丁01_1.mp4', '18镜补丁01_2.mp4')) for f in r1['文件']), f'导入补丁并改名：{r1["文件"]}')
            j = await wait(await call('measure_run', project=proj, patch=0))
            ap = j['result']['applied']
            t = ap['变换']
            check(ap['起点'] == [0, 169], f'测量起点 {ap["起点"]}（设置单 0, 169）')
            check(abs(t['缩放'] - 0.8576) < 0.002 and abs(t['tx'] - 1309.7) < 2 and abs(t['ty'] - 171.9) < 2,
                  f'测量变换 缩放 {t["缩放"]:.4f} tx {t["tx"]:.1f} ty {t["ty"]:.1f}（设置单 0.8576 / 1309.7 / 171.9）')
            print('  测量警告：', j['result'].get('warnings'))
            rev = (await call('project_status', project=proj))['版本']
            sets = {'补丁.0.变换': {'缩放': 0.8576, 'tx': 1309.7, 'ty': 171.9},
                    '补丁.0.替换区': [[1400, 236, 2200, 1680]],
                    '补丁.0.羽化': [60, 52, 28, 120],
                    '补丁.0.调色参照': {'框': [[None, 190, None, 300], [1330, None, 1420, None], [2195, None, 2226, None]],
                                     '排除': [[None, 1500, None, None]]},
                    '补丁.0.调色': {'方式': '只偏移', '平滑': 9},
                    '补丁.0.交叉淡化': {'自动找': [181, 227], '长度': 12, '比较区': [150, 100, 950, 1100], '曲线': '线性'},
                    '工作区': [1312, 176, 920, 1640], '像素中心': 0.0,
                    '出片': {'方式': '整幅', '编码': 'x265', 'crf': 4}}
            for k, v in sets.items():
                r = await call('param_set', project=proj, path=k, value=v, base_rev=rev); rev = r['版本']
            bad = await s.call_tool('param_set', {'project': proj, 'path': '补丁.0.羽化', 'value': 6, 'base_rev': rev - 1})
            txt = json.dumps(getattr(bad, 'structured_content', None), ensure_ascii=False) + ''.join(getattr(c, 'text', '') for c in bad.content)
            check('改过' in txt, '拿旧版本号改参数被拒绝（防互相覆盖）')
            st = await call('project_status', project=proj)
            check(st['还差'] == [], '参数齐了，可以渲染')
            j = await wait(await call('render_samples', project=proj, frames=[0, 200, 408]))
            img = await call('frame_get', project=proj, layer='diff', n=200, max_side=800)
            check(getattr(img, 'type', '') == 'image', f'frame_get 差分图返回图片（{getattr(img, "mime_type", "")}）')
            img = await call('frame_get', project=proj, layer='sample', n=200, roi=[1400, 236, 800, 600], max_side=800)
            check(getattr(img, 'type', '') == 'image', 'frame_get 样张局部返回图片')
            j = await wait(await call('render_full', project=proj))
            out = j['result']['out']
            check(os.path.basename(out).endswith('18镜修复_V1.mp4'), f'成片命名 {os.path.basename(out)}')
            m = subprocess.run(['ffmpeg', '-v', 'error', '-i', out, '-map', '0:v', '-c', 'copy', '-f', 'md5', '-'],
                               capture_output=True, text=True).stdout.strip().split('=')[-1]
            check(m == DELIVERED_MD5, f'成片视频数据 md5 {m}（交付片 {DELIVERED_MD5}）')
            h = (await call('history', project=proj))['history']
            check(all(x['来源'] == 'Claude' for x in h), f'修改记录 {len(h)} 条，来源都是 Claude')


if __name__ == '__main__':
    asyncio.run(main(sys.argv[1]))
