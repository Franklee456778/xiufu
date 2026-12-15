"""任务进程：python -m xiufu.worker 任务.json

引擎服务把耗时的活（测量、对齐核对、样张、整条出片）放进单独的进程跑：算崩了不拖垮服务，服务也一直能响应。
导出生成素材（export）、生成代理（proxy）也在这里跑。
和服务之间只靠 stdout 的行通信：
  @progress {"done": n, "total": N}
  @result {...}
  @error 说明
其余行是日志，服务原样存进任务日志。
"""
import json, os, sys, time, traceback


def emit(tag, obj):
    print(f'@{tag} ' + (obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False)), flush=True)


def main(job_file):
    with open(job_file, encoding='utf-8') as f:
        job = json.load(f)
    say = lambda s: print(s, flush=True)
    last = [0.0]

    def progress(done, total):
        if time.time() - last[0] > 1 or done == total:
            last[0] = time.time(); emit('progress', {'done': done, 'total': total})

    t = job['type']; a = job['args']
    if t == 'measure':
        from .measure import measure_run
        rep = measure_run(a['orig'], a['patches'], a['out'], a.get('audio'))
        emit('result', {'report': os.path.join(a['out'], 'report.json'), 'warnings': rep.get('warnings', []),
                        'segments': [{k: s.get(k) for k in ('name', 'start', 'audio_offset', 'audio_conf', 'consistent_frac',
                                                              'sharpness_ratio', 'hard_frames', 'exposure_jumps')}
                                     | {'geo': {k: v for k, v in s.get('geo', {}).items() if k != 'samples'}}
                                     for s in rep.get('segments', [])]})
        return
    if t == 'export':
        from .export import run
        emit('result', run(a['args'], a['outs'], progress=progress, say=say))
        return
    if t == 'upscale_blur_track':
        from .upscale import track_blur
        emit('result', track_blur(a, progress=progress, say=say))
        return
    if t == 'upscale':       # 提升画质素材（深度 / 人头模糊）
        from .upscale import run
        emit('result', run(a, progress=progress, say=say))
        return
    if t == 'solve':
        from .solve import run
        emit('result', run(a, progress=progress, say=say))
        return
    if t == 'auto':
        from .auto import run
        emit('result', run(a, progress=progress, say=say))
        return
    if t in ('hand', 'region_track'):      # 替换区「跟着人动」和手画遮罩同一套跟踪
        from .handmask import run
        emit('result', run(a, progress=progress, say=say))
        return
    if t == 'face':          # 人脸涂绿：找脸（可接着整幅出片）
        from .face import run
        emit('result', run(a, progress=progress, say=say))
        return
    if t == 'face_render':   # 人脸涂绿：按工程现在的设置整幅出片
        from .face import render
        emit('result', render(a, progress=progress, say=say))
        return
    if t == 'track':
        from .track import run
        emit('result', run(a, progress=progress, say=say))
        return
    if t == 'pack':
        import shutil
        done, tot = 0, max(1, len(a['plan']))
        for m in a['plan']:
            dst = os.path.join(a['dir'], m['到']); os.makedirs(os.path.dirname(dst), exist_ok=True)
            say(f'拷 {m["何处"]}：{m["源"]}')
            if os.path.isdir(m['源']): shutil.copytree(m['源'], dst, dirs_exist_ok=True)
            elif not (os.path.exists(dst) and os.path.getsize(dst) == os.path.getsize(m['源'])): shutil.copy2(m['源'], dst)
            done += 1; progress(done, tot)
        note = os.path.join(a['dir'], '交接说明.md')
        with open(note, 'w', encoding='utf-8') as f:
            f.write(f'# {a["镜号"]} 修复工程（交接）\n\n'
                    f'- 打包时软件版本：视频修复工具 {a["version"]}（对方的软件要这一版或更新，旧版会拒绝打开）\n'
                    f'- 用法：整个文件夹拷过去，在视频修复工具里「打开工程…」选这个文件夹（或拖进窗口）；撤销历史、改动日志都在\n'
                    f'- 已拷进来：{"、".join(m["到"] for m in a["plan"]) or "（本来就都在工程里）"}\n'
                    f'- 工序：{"、".join(a["工序"]) or "无"}；素材：{"、".join(f"{n}（{k}）" for n, k in a["素材"]) or "无"}\n'
                    + (f'- ⚠ 打包时就找不到的文件：{"；".join(f"{w} {p}" for w, p in a["missing"])}\n' if a['missing'] else '')
                    + '- 重做 SAM 遮罩要本机有 SAM 2 环境；重做抠像要装 Fusion Studio；参考片的底片（8K）没拷进来，重建参考片缓存时要另给\n')
        emit('result', {'拷了': a['plan'], '说明': note})
        return
    if t == 'asset' and a.get('种类') == '抠像':
        from .keying import run
        emit('result', run(a, progress=progress, say=say))
        return
    if t == 'asset' and a.get('种类') in ('参考片', '替换区反推'):
        from .reference import run
        emit('result', run(a, progress=progress, say=say))
        return
    if t == 'asset':
        from .sam import run
        emit('result', run(a, progress=progress, say=say))
        return
    if t == 'proxy':
        from .proxy import run
        emit('result', run(a, progress=progress, say=say))
        return
    if t == 'web':         # 网页界面用的预览片（webui.py）
        from .webui import transcode
        emit('result', transcode(a, progress=progress, say=say))
        return
    if t == 'qc':          # 审片（review.py）；成片接缝修整工程另外量原来的四项验收
        from . import qc, review
        r = {'视频': a['video']}
        if qc.has_seamfix(a['cfg']):
            say('量成片接缝修整的验收数字…'); r['质检'] = qc.seamfix_metrics(a['cfg'], a['video'], say=say)
        r['审片'] = review.run(a, progress=progress, say=say)
        emit('result', r)
        return
    from .compose import 任务
    if t == 'preview':      # 预览：同一套合成，只换成硬件快速编码、不做两遍压缩
        t0 = time.time(); cfg = a['cfg']
        cfg['出片'] = {**{k: v for k, v in cfg['出片'].items() if k not in ('压缩', '保留中间文件')}, '编码': '预览'}
        os.makedirs(os.path.dirname(a['out']), exist_ok=True)
        r = 任务(cfg, say=say).run('full', out=a['out'], progress=progress)
        r['用时'] = round(time.time() - t0, 1)
        say(f'预览出好了：{r["frames"]} 帧，{r["用时"]} 秒')
        emit('result', r)
        return
    T = 任务(a['cfg'], say=say)
    if a.get('steps'): T.trace = {}
    if t == 'align':
        emit('result', T.align())
    elif t == 'samples':
        r = T.run('test', want=a['frames'], out=a['out'], progress=progress)
        with open(os.path.join(a['out'], 'meta.json'), 'w', encoding='utf-8') as f:
            from .frames import cfg_hash
            json.dump({'work': r['work'], 'overlay': r['overlay'], 'frames': r['frames'], 'rev': job.get('rev'),
                       'cfg': cfg_hash(a['cfg'])}, f)
        emit('result', r)
    elif t == 'full':
        r = T.run('full', out=a['out'], progress=progress)
        from . import qc
        if qc.has_seamfix(a['cfg']):          # 成片接缝修整：出完马上量验收数字（和成片原样比）
            say('量验收数字…'); r['质检'] = qc.seamfix_metrics(a['cfg'], a['out'], say=say)
        emit('result', r)
    else:
        raise ValueError(f'没有这种任务：{t}')


if __name__ == '__main__':
    try:
        main(sys.argv[1])
    except Exception as e:
        traceback.print_exc()
        emit('error', f'{type(e).__name__}: {e}')
        sys.exit(1)
