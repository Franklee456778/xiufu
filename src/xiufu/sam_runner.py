"""SAM 2 视频跟踪（用 SAM 2 自己的 Python 环境跑：python -I sam_runner.py 任务.json；不导入 xiufu）。

照搬第16、22镜的 sam_track.py / sam_refine.py：
- 第一遍：在若干帧给点 / 框提示（同一个对象可以在多帧给），从第 0 帧往后传
- 第二遍（可选）：给点的那一帧 SAM 直接出的遮罩发花，传播出来的帧干净——拿第一遍里干净的几帧遮罩当提示（add_new_mask），
  从最早的那帧往后传、再往前传，这样每帧都是传播结果
- 手画遮罩（handmask.py）：提示是遮罩（"mask" = png 文件，非 0 = 遮罩，add_new_mask）；"双向" = 第一遍从最早的提示帧往后传完再往前传
任务.json：{"帧": 帧目录(00000.jpg…), "提示": [{"obj","frame","box","pos","neg" | "mask"}], "双向": false, "第一遍": 输出.npy, "第二遍帧": [..] | null,
           "第二遍": 输出.npy, "模型": checkpoint, "配置": "configs/sam2.1/sam2.1_hiera_l.yaml"}
输出 (帧, 对象, 高, 宽) uint8 = 软概率 × 255。stdout 一行一个 @progress {"done","total"}。
"""
import json, os, sys
os.environ.setdefault('PYTORCH_ENABLE_MPS_FALLBACK', '1')
import numpy as np, torch
from PIL import Image
from sam2.build_sam import build_sam2_video_predictor


def prob(x):
    return (255 / (1 + np.exp(-np.clip(x, -30, 30)))).astype(np.uint8)


def main(jf):
    a = json.load(open(jf, encoding='utf-8'))
    # Mac 有 Metal 用 mps（照旧）；Windows 有 NVIDIA 用 cuda（SAM 2 官方用法：bfloat16 自动混合精度，老显卡不支持 bf16 就全精度）
    dev = 'mps' if torch.backends.mps.is_available() else 'cuda' if torch.cuda.is_available() else 'cpu'
    amp = dev == 'mps' or (dev == 'cuda' and torch.cuda.is_bf16_supported())
    pred = build_sam2_video_predictor(a['配置'], a['模型'], device=dev)
    fdir = a['帧']
    n = len([f for f in os.listdir(fdir) if f.endswith('.jpg')])
    pr = a['提示']
    both = bool(a.get('双向'))
    total = n * (1 + (1 if both else 0) + (2 if a.get('第二遍帧') else 0))
    done = 0
    with torch.autocast(dev, dtype=torch.bfloat16) if amp else torch.no_grad():
        st = pred.init_state(video_path=fdir, offload_video_to_cpu=True)
        h, w = st['video_height'], st['video_width']
        res = np.zeros((n, 1 + max(p['obj'] for p in pr), h, w), np.uint8)
        for p in pr:
            if p.get('mask'):
                pred.add_new_mask(st, frame_idx=p.get('frame', 0), obj_id=p['obj'], mask=np.asarray(Image.open(p['mask']).convert('L')) > 0)
                continue
            pts = p.get('pos', []) + p.get('neg', [])
            lab = [1] * len(p.get('pos', [])) + [0] * len(p.get('neg', []))
            pred.add_new_points_or_box(st, frame_idx=p.get('frame', 0), obj_id=p['obj'], box=np.float32(p['box']) if p.get('box') else None,
                                       points=np.float32(pts) if pts else None, labels=np.int32(lab) if pts else None)
        k0 = min(p.get('frame', 0) for p in pr)
        for rev in ((False, True) if both else (False,)):
            for fi, oids, ml in pred.propagate_in_video(st, start_frame_idx=k0 if both else None, reverse=rev):
                l = ml[:, 0].float().cpu().numpy()
                for oi, x in zip(oids, l): res[fi, int(oi)] = prob(x)
                done += 1
                if done % 12 == 0: print('@progress ' + json.dumps({'done': min(done, total), 'total': total}), flush=True)
        np.save(a['第一遍'], res)
        ks = a.get('第二遍帧')
        if ks:
            pred.reset_state(st)
            A = res
            res = np.zeros(A.shape, np.uint8)
            for k in ks:
                for j in range(A.shape[1]):
                    pred.add_new_mask(st, frame_idx=k, obj_id=j, mask=np.asarray(A[k, j]) > 127)
            for rev in (False, True):
                for fi, oids, ml in pred.propagate_in_video(st, start_frame_idx=min(ks), reverse=rev):
                    l = ml[:, 0].float().cpu().numpy()
                    for oi, x in zip(oids, l): res[fi, int(oi)] = prob(x)
                    done += 1
                    if done % 12 == 0: print('@progress ' + json.dumps({'done': min(done, total), 'total': total}), flush=True)
            np.save(a['第二遍'], res)
    print('@progress ' + json.dumps({'done': total, 'total': total}), flush=True)


if __name__ == '__main__':
    main(sys.argv[1])
