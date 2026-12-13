"""M1 验收（MCP 部分）：只通过 MCP（xiufu mcp，来源记 Claude）在一个已有工程上加横版导出框和黑色颜色块、打关键帧、看分段、导出 Flow。
界面开着同一个工程时，框和颜色块应该马上出现在画面上（引擎推事件）。
用法：.venv/bin/python tests/mcp_m1.py 工程目录
"""
import asyncio, json, os, sys

from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def check(ok, msg):
    print(('✓ ' if ok else '✗ ') + msg, flush=True)
    if not ok: raise SystemExit(1)


async def main(proj):
    params = StdioServerParameters(command=os.path.join(ROOT, '.venv/bin/xiufu'), args=['mcp'], env={'XIUFU_SOURCE': 'Claude'})
    async with stdio_client(params) as (r, w):
        async with ClientSession(r, w) as s:
            await s.initialize()
            names = {t.name for t in (await s.list_tools()).tools}
            need = {'boxes_get', 'box_add', 'box_set', 'box_remove', 'block_add', 'block_set', 'block_remove', 'key_set',
                    'key_remove', 'export_plan', 'export_run', 'proxy_build', 'audio_set', 'redo'}
            check(need <= names, f'MCP 有 M1 的 {len(need)} 个新工具')

            async def call(tool, **args):
                res = await s.call_tool(tool, args)
                for c in res.content:
                    if c.type == 'image': return c
                sc = getattr(res, 'structured_content', None)
                d = sc if sc is not None else json.loads(res.content[0].text)
                d = d.get('result', d) if isinstance(d, dict) and set(d) == {'result'} else d
                if isinstance(d, dict) and d.get('error') and 'state' not in d: raise SystemExit(f'✗ {tool}: {d["error"]}')
                return d

            st = await call('project_status', project=proj)
            W, H = st['原片']['宽'], st['原片']['高']
            r = await call('box_add', project=proj, orient='横', rect=[200, 300, 1600])
            box = r['导出框']
            check(r['框'][2] * 9 == r['框'][3] * 16, f'加横版导出框 {box}：{r["框"]}，放大 {r["放大倍数"]} 倍')
            b = (await call('block_add', project=proj, box=box, color='黑', rect=[700, 600, 300, 300]))['颜色块']
            await call('key_set', project=proj, block=b, frame=0)
            await call('key_set', project=proj, block=b, frame=200, rect=[900, 650, 300, 300])
            bx = [x for x in (await call('boxes_get', project=proj))['value'] if x['编号'] == box][0]
            check([k['帧'] for k in bx['颜色块'][0]['关键帧']] == [0, 200], '黑色颜色块打了第 0、200 帧两个关键帧')
            pl = await call('export_plan', project=proj, box=box, platform='Flow', out_frame=299)
            check([(x['起帧'], x['止帧']) for x in pl['段']] == [(0, 239), (192, 299)], f'Flow 分段（出点 299）：{[(x["起帧"], x["止帧"]) for x in pl["段"]]}')
            j = await call('export_run', project=proj, box=box, platform='Flow', out_frame=299)
            while j['state'] in ('queued', 'running'):
                j = await call('job_wait', job=j['id'], timeout=300)
            check(j['state'] == 'done', f'导出完成：{[os.path.basename(f) for f in j["result"]["文件"]]}')
            img = await call('frame_get', project=proj, layer='export', n=250, patch=j['result']['导出']['导出'], seg=1, max_side=600)
            check(getattr(img, 'type', '') == 'image', 'frame_get 能看导出文件里的帧')
            h = (await call('history', project=proj, n=6))['history']
            check(all(x['来源'] == 'Claude' for x in h[-5:]), '这几步的来源都记成 Claude')


if __name__ == '__main__':
    asyncio.run(main(os.path.abspath(sys.argv[1])))
