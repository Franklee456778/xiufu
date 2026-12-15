"""MCP 接口：xiufu mcp（stdio）。Claude Code、Codex 都用它操作视频修复工具。

所有工具都转给引擎服务（xiufu.server），和界面用的是同一套命令：改工程排队走单写入者、记来源。
来源由环境变量 XIUFU_SOURCE 定（Claude / Codex），默认 Claude。
"""
import logging, os
from typing import Any

from mcp.server.mcpserver import Image, MCPServer

from .client import Client, EngineError

SOURCE = os.environ.get('XIUFU_SOURCE', 'Claude')
INTERNAL_CMDS = {'upscale_record', 'face_apply', 'export_record', 'version_add', 'measure_record', 'track_apply', 'solve_apply', 'auto_apply', 'settings_apply'}  # 同 server.py
logging.getLogger('httpx').setLevel(logging.WARNING)   # 每个请求一行 INFO，会刷满智能体的日志
_c = None


def C():
    global _c
    if _c is None: _c = Client(SOURCE)
    return _c


INSTRUCTIONS = """视频修复工具（打补丁）。流程：
1. project_create（原片）或 project_import_settings（旧设置单）建工程，记住返回的「工程」路径，后面都传它
   备料（导出生成素材）：boxes_get 看导出框和颜色块 → export_plan 看分段 → export_run 导出（H3 一段；Flow 每段 ≤10 秒、段间重叠 2 秒）
   导出框、颜色块是用户在界面上画的：只在用户要求时才用 box_* / block_* / key_* / stroke_* 增删改。不提交任何生成平台。
   手画遮罩（用户用笔刷画、SAM 2 跟着人走）：boxes_get 里颜色块的「手画」；frame_get layer=paint 看导出画面涂好的样子
   人脸涂绿（给 Flow / Kling / H3 重新生成脸）：face_detect（box 给了 = 导出时涂好；render=true = 一键整幅出片）→ face_get 看每个人 →
   face_set 改涂不涂、进出画关键帧、椭圆大小 → face_render 整幅出片（导出/ZB_日期_镜号绿脸NN.mp4）或 export_run
2. patch_import 导入补丁（Flow 多段一起传，自动改名 ZB_日期_镜号补丁01_1…）
3. patch_solve 一键求解（推荐）：认补丁（是从导出素材生成的就按已知几何对齐，否则按老办法测量）→ 自动定替换区（台阶形，接缝压在全段一致、平坦处，
   不顺带换掉别人）、清晰度、调色、多段拼接，一次写进工程（可撤销）；看返回的报告和证据图（测量/求解_任务号/）
   也可以分步：measure_run 测起点和空间映射；param_set 改替换区、羽化、调色参照等（原片坐标；规则见 01-项目/打补丁/CLAUDE.md）
4. 需要时 param_set 微调（智能体判断自动结果不对时；改了什么会记来源）
5. render_samples 先渲难帧 → frame_get 看 sample / diff 层 → preview_render 出预览，请用户在界面上整段播一遍（人工审核）→ 满意再 render_full
   用户看出替换区不对的地方用笔刷改（region_stroke_add，可只改一段帧），改完重出预览；preview_get 看预览和审核是不是按现在的设置
6. 长任务返回任务号，用 job_wait 等
7. 补丁已在别处合成好、只有成片和底片：原片 = 成片；reference_build 做参考片 → region_infer 反推替换区（或登记用户的）→
   param_set 出片 = {"方式":"YUV增量", ...} → op_add 成片接缝修整（颜色规则先量这一镜人物和墙、玻璃的颜色分布）→ 样张 → 出成片（自动量验收数字，也可 qc_run）
8. 抠绿幕：原片 = 绿幕素材；key_build（Fusion Delta Keyer）→ param_set 出片 = {"方式":"透明","抠像":名字,…} → 样张 → 出成片（ProRes 4444 带透明通道）
8b. 矩形替换+调色不够时用「工序 + 素材 + 逃生舱」（0.5+）：
   - 纯数据逃生舱（首选，无需 op_trust）：外部 Python 算好的逐帧软 Alpha `.npy`（(帧, 对象, 高, 宽) uint8）用 asset_add 登记后，直接
     `param_set 补丁.0.替换区遮罩 = "素材名#对象"` 接管主替换区；外部算好的 DTW 非线性时间对齐直接 `param_set 补丁.0.段.0.帧映射 = [p0, p1, ...]`
     接管取帧——自动复用 xiufu 色彩标签、外圈调色、界面预览、审片与 10 位交付，严禁脱离 xiufu 另写整套 ffmpeg 出片脚本
   - 工序逃生舱：op_kinds 看自带工序与参数 → asset_build（SAM 2）或 asset_add 做遮罩，frame_get layer=mask 看遮罩 → op_add 按顺序加工序
     （分区羽化 / 低频校正 / 抹掉 / 盖回原片 / 换色，或 工程/工序/名.py 的试验工序「工程:名」+ self.evidence 吐自定义诊断图，经 op_trust 信任）
     → render_samples(steps=True) → frame_get layer=step / evidence 逐道看画面和证据图。补丁停用：param_set 补丁.N.停用 = true
8c. 审片（交付前、改完一版后）：qc_run 审最新成片（自动和上一版比）→ 先看总览的数字：三分类「新出现」、越界改动、必查帧、九宫格可疑格 →
   qc_get 看细节数字 → 只打开数字指到的图 frame_get(layer="qc", name="审片目录/接触表")。「两版都有」的不用反复追，只追新出现的
8d. 提升画质素材（给 Seedance 2.5 的 @视频1，11-27）：depth_status 看深度环境（没有就让用户跑 xiufu depth setup）→ upscale_plan 看设置、σ、分段和平台时长 →
   upscale_set 存设置（路线 人头模糊 / 全帧深度 / 原片；模糊档 0–10，7 = 用户的「模糊7」；范围 = 只处理一段）→ upscale_run → job_wait →
   upscale_get 看报告（漏脸帧、深度闪烁）→ 打开 6 帧验收图看一遍。深度只用 Depth-Anything-V2-Small（Apache-2.0），软件里锁死
   侧脸镜头头顶 / 后脑勺露在深度里（椭圆只跟着脸走，会带出原片发型）：asset_build 跟踪整颗头含头发 → upscale_set 人头 = {"来源": "Vision", "整头": "素材名#对象"}（和椭圆取并集；报告 人头.整头 看覆盖）
   平台规格（每段最长、重叠、Seedance 平台时长取整）：platform_specs。补丁只用其中几帧、整体挪几帧：patch_range
9. 软件比这个窗口新时（专门工具里找不到某个命令或参数）：engine_help 看引擎现在能做什么，用 engine_cmd / engine_job 转发
改工程时可以带 base_rev（project_status 里的「版本」）防止和别人同时改冲突。不要改用户画的框。"""

mcp = MCPServer(name='视频修复工具', instructions=INSTRUCTIONS)


def _call(fn, *a, **k):
    try:
        return fn(*a, **k)
    except EngineError as e:
        return {'error': str(e)}


@mcp.tool()
def project_create(original: str, dir: str = '', shot: str = '', audio: str = '') -> dict[str, Any]:
    """新建修复工程。original=原片路径；dir 默认是原片同一文件夹下的「修复工程」；shot=镜号（如「15镜」，认不出时才需要）；audio=原片没音轨时的主音频。"""
    dir = dir or os.path.join(os.path.dirname(os.path.abspath(original)), '修复工程')
    return _call(C().post, '/project/create', {'original': original, 'dir': dir, 'shot': shot or None,
                                                'audio': audio or None, 'source': SOURCE})


@mcp.tool()
def project_import_settings(settings: str, dir: str, allow_exec: bool = False) -> dict[str, Any]:
    """把旧的 设置单.py（01-项目/打补丁 的 合成.py 用的）转成新工程，补丁按规范名复制进工程，参数原样带过来。
    默认 allow_exec=False 只做纯静态 AST 解析（不执行代码）；仅当旧文件含动态语句且经人工审阅并获用户明确同意后，才可传 allow_exec=True。"""
    return _call(C().post, '/project/import_settings', {'settings': settings, 'dir': dir, 'source': SOURCE, 'allow_exec': allow_exec})


@mcp.tool()
def project_status(project: str) -> dict[str, Any]:
    """工程概况：版本号、原片、补丁（起点、有没有变换、替换区）、出片设置、已出的成片、出片前还差什么。"""
    return _call(C().get, '/project/status', dir=project)


@mcp.tool()
def project_get(project: str, path: str = '') -> dict[str, Any]:
    """读 project.json 的某一部分，path 用点分（如「补丁.0」「出片」）；不给 path 读全部。"""
    return _call(C().get, '/project/get', dir=project, path=path)


@mcp.tool()
def patch_import(project: str, files: list[str], name: str = '', starts: list[int] | None = None) -> dict[str, Any]:
    """导入一个补丁：files 是这个补丁的各段（Flow 多段按先后顺序）。复制进工程并改名 ZB_日期_镜号补丁NN(_段)；starts=各段起点（原片帧号，不知道就不填，由 measure_run 测）。"""
    return _call(C().cmd, project, 'patch_import', {'files': files, 'name': name or None, 'starts': starts})


@mcp.tool()
def patch_range(project: str, patch: int = 0, range: list[int] | None = None, shift: int = 0, clear: bool = False) -> dict[str, Any]:
    """补丁在时间上怎么用（可撤销）：range = [起, 止]（原片帧号，含在内）= 补丁只覆盖原片这几帧，范围外原片原样；clear = 去掉范围（整段都用）；
    shift = 整体挪几帧（正数往后，各段起点、范围、淡入淡出一起挪）。"""
    return _call(C().cmd, project, 'patch_range', {'patch': patch, 'range': range, 'shift': shift, 'clear': clear})


@mcp.tool()
def platform_specs() -> dict[str, Any]:
    """生成平台规格表：H3 一段整条；Flow 每段 ≤10 秒、重叠 2 秒；Seedance2.5（别名 SD2.5）单条 ≤30 秒、超长重叠 2 秒、平台时长取不短于片段的最小整数秒。
    导出（export_plan / export_run）和提升画质（upscale_*）都按这张表自动分段。"""
    return _call(C().get, '/platforms')


@mcp.tool()
def depth_status() -> dict[str, Any]:
    """深度环境能不能用：Depth-Anything-V2-Small（Apache-2.0，锁死快照和权重 sha256；Base/Large/Giant 是 CC-BY-NC，不用）。
    不能用时「问题」里写了怎么装（终端 xiufu depth setup）。"""
    return _call(C().get, '/depth/status')


@mcp.tool()
def upscale_plan(project: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """提升画质：不跑，看一眼。params 盖过工程里存的设置（不改工程）。返回合并后的设置、实际 模糊σ / 羽化σ、范围、分段和平台时长、音频怎么处理、深度环境、警告。"""
    import json as _j
    return _call(C().get, '/upscale/plan', dir=project, params=_j.dumps(params or {}, ensure_ascii=False))


@mcp.tool()
def upscale_set(project: str, params: dict[str, Any] | None = None, reset: bool = False) -> dict[str, Any]:
    """存提升画质的设置（可撤销），只给要改的项：
    路线 = 人头模糊（默认：人头原片高斯模糊、其余深度灰度）| 全帧深度（有闭眼、犯困）| 原片（直接提）；
    模糊档 = 0–10（7 = 用户的「模糊7」= σ5 @768 高，按画面高度换算，1080 高 ≈ σ7）；模糊σ / 羽化σ = 直接给像素 σ（盖过档位，null = 按档位）；
    人头 = {"来源": "Vision"}（macOS 人脸，默认；可加 "人": [{编号, 涂, 边, 关键帧}]、"椭圆": {宽, 高, 上移, 后偏}；侧脸露头顶、后脑勺时加 "整头": "素材名#对象"（asset_build 跟踪的整颗头含头发，和椭圆取并集，"外扩" 默认 20 @1080））或 {"来源": "Haar", "配置": tracks.json 路径}（旧镜头复现）；
    范围 = [入点, 出点]（含在内，只处理原片这一段；null = 整条）；深度 = {低分位 2, 高分位 92, 平滑 15, 上限 1.13}；平台 = Seedance2.5 / Flow / H3；编码 = {crf 16, 预设}。
    reset = 先清回默认。"""
    return _call(C().cmd, project, 'upscale_set', {'params': params or {}, 'reset': reset})


@mcp.tool()
def upscale_run(project: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    """出提升画质素材：工程/提升画质/ZB_日期_镜号提升画质NN(_段).mp4（libx264 crf16，原片音轨整条时直拷）+ _6帧验收.jpg + _报告.json。
    params 只这一次盖过存的设置。超过平台单条最长自动分段。返回任务号，用 job_wait 等。不会提交任何生成平台。"""
    return _call(C().job, project, 'upscale', {'params': params or {}})


@mcp.tool()
def upscale_get(project: str) -> dict[str, Any]:
    """提升画质：工程里存的设置、默认值、出过的记录（文件、验收图、报告路径）、最新一条的报告（人头覆盖 / 漏脸帧、深度闪烁、睁眼数字（只作参考）、平台时长）。"""
    return _call(C().get, '/upscale/get', dir=project)


@mcp.tool()
def param_set(project: str, path: str, value: Any, base_rev: int | None = None) -> dict[str, Any]:
    """改一个参数。path 点分，例：补丁.0.替换区 = [[x0,y0,x1,y1],...]（原片坐标，多个矩形 = 台阶形）；
    补丁.0.替换区遮罩 = "素材名#对象"（直接用 asset_add 登记的软 Alpha .npy 接管替换区）；补丁.0.羽化 = 6 或 [左,上,右,下]；
    补丁.0.调色 = {"方式":"增益+偏移"|"只偏移"|"无", "斜率范围":[0.97,1.03], "最小跨度":0.18, ...}；补丁.0.调色参照 = {"外圈":[10,28]} 或 {"框":[...],"排除":[...]}；
    补丁.0.变换 = {"缩放","旋转","tx","ty"}；补丁.0.段.0.起点；补丁.0.段.0.帧映射 = [0,0,1,2,...]（DTW 逐帧时间映射表）；补丁.0.交叉淡化；工作区；出片.压缩.码率。返回旧值，可用 undo 撤销。"""
    return _call(C().cmd, project, 'param_set', {'path': path, 'value': value}, base_rev)


@mcp.tool()
def undo(project: str) -> dict[str, Any]:
    """撤销上一步修改（可以连续撤销多步；编号、成片记录、导出档案不回退）。"""
    return _call(C().cmd, project, 'undo')


@mcp.tool()
def redo(project: str) -> dict[str, Any]:
    """重做刚撤销的那一步（撤销后又改了别的就不能重做）。"""
    return _call(C().cmd, project, 'redo')


@mcp.tool()
def audio_set(project: str, file: str = '', start: float = 0.0) -> dict[str, Any]:
    """原片没音轨时设音频文件（导出、代理都用它）。start = 原片第 0 帧对应音频文件的第几秒（这一镜自己的音频就是 0；整首歌就填这一镜在歌里的起点）。
    file 留空 = 去掉，改用原片自己的音轨。"""
    return _call(C().cmd, project, 'audio_set', {'file': file or None, 'start': start})


@mcp.tool()
def boxes_get(project: str) -> dict[str, Any]:
    """导出框和颜色块的全部内容：编号、方向（竖 9:16 / 横 16:9）、框 [x,y,宽,高]（原片像素）、入点出点（含在内的帧号，null = 整条）、
    颜色块（颜色、关键帧：帧号 null = 整段固定；有帧号的关键帧之间直线过渡）。
    「遮罩」= 按遮罩形状涂（引用、外扩、补洞、羽化）；「手画」= 用户用笔刷画的遮罩：裁切、提示帧（每帧的笔画：粗 = 直径、擦、点 原片坐标；
    底 = 从那次跟踪结果的那一帧开始加减）、跟踪（素材、指纹、可疑帧段；指纹和现在的笔画对不上 = 改过还没重跟）。
    看涂好的样子：frame_get(layer="paint", patch=导出框编号, n=帧)。"""
    return _call(C().get, '/project/get', dir=project, path='导出框')


@mcp.tool()
def box_add(project: str, orient: str, rect: list[float], name: str = '') -> dict[str, Any]:
    """加导出框：orient = 竖 / 横，rect = [x, y, 宽] 原片像素（高按比例算；宽取 9 或 16 的整数倍，超出画面自动推回）。只在用户要求时用。"""
    return _call(C().cmd, project, 'box_add', {'orient': orient, 'rect': rect, 'name': name or None})


@mcp.tool()
def box_set(project: str, box: int, rect: list[float] | None = None, orient: str = '', name: str = '',
            in_frame: int | None = None, out_frame: int | None = None, clear_in_out: bool = False) -> dict[str, Any]:
    """改导出框（编号 box）：rect 移动/缩放、orient 换方向、name 改名、in_frame / out_frame 入点出点（含在内），clear_in_out 清掉入出点（= 整条）。
    颜色块在原片坐标上，不跟着框走。只在用户要求时用。"""
    a = {'rect': rect, 'orient': orient or None, 'name': name or None}
    if clear_in_out: a.update(in_frame=None, out_frame=None)
    if in_frame is not None: a['in_frame'] = in_frame
    if out_frame is not None: a['out_frame'] = out_frame
    return _call(C().cmd, project, 'box_set', {'box': box, **a})


@mcp.tool()
def box_remove(project: str, box: int) -> dict[str, Any]:
    """删掉导出框（连同里面的颜色块）。只在用户要求时用。"""
    return _call(C().cmd, project, 'box_remove', {'box': box})


@mcp.tool()
def block_add(project: str, box: int, color: str, rect: list[float] | None = None, frame: int | None = None,
              mask: dict[str, Any] | None = None, face: bool = False) -> dict[str, Any]:
    """在导出框 box 里加颜色块：color = 红 / 黑 / 绿，rect = [x, y, 宽, 高] 原片坐标；frame 不给 = 整段固定，给了 = 从这帧起打关键帧。
    mask 给了 = 按遮罩涂（衣服涂绿这种，形状逐帧跟着遮罩）：{"引用": ["素材名#对象", ...], "外扩": 4, "补洞": true, "羽化": 0.7, "门槛": 127,
    "换帧": {"0": 1}}（遮罩先 asset_build 用 SAM 做）。face = true：人脸涂绿（按工程「人脸」每帧涂椭圆，先 face_detect）。只在用户要求时用。"""
    return _call(C().cmd, project, 'block_add', {'box': box, 'color': color, 'rect': rect, 'frame': frame, 'mask': mask, 'face': face})


@mcp.tool()
def block_set(project: str, block: int, color: str = '', rect: list[float] | None = None,
              mask: dict[str, Any] | None = None, model: str = '') -> dict[str, Any]:
    """改颜色块（编号 block）：color 换颜色；rect 给了 = 整段固定在这个位置（去掉关键帧）；
    mask = 按遮罩涂 / 手画遮罩的涂法 {"外扩": 4, "补洞": true, "羽化": 0.7}（只给要改的）；
    model = 手画遮罩下次跟踪用的 SAM 2.1 模型 大 / 中 / 小。只在用户要求时用。"""
    return _call(C().cmd, project, 'block_set', {'block': block, 'color': color or None, 'rect': rect, 'mask': mask, 'model': model or None})


@mcp.tool()
def stroke_add(project: str, frame: int, stroke: dict[str, Any], block: int | None = None, box: int | None = None,
               color: str = '') -> dict[str, Any]:
    """手画遮罩加一笔：stroke = {"粗": 笔刷直径, "擦": false, "点": [[x, y], ...]}（原片像素），画在第 frame 帧。
    block 不给 = 在导出框 box 里新建一块（color = 红 / 黑 / 绿）；跟踪过的块在新的一帧画 = 修正帧（从那一帧的跟踪结果开始加减）。
    画完用 hand_track 跟踪才会逐帧跟着走。手画遮罩是用户画的：只在用户要求时用。"""
    return _call(C().cmd, project, 'stroke_add', {'frame': frame, 'stroke': stroke, 'block': block, 'box': box, 'color': color or None})


@mcp.tool()
def stroke_clear(project: str, block: int, frame: int) -> dict[str, Any]:
    """清掉手画遮罩第 frame 帧的全部笔画（这一帧不再是提示帧）。只在用户要求时用。"""
    return _call(C().cmd, project, 'stroke_clear', {'block': block, 'frame': frame})


@mcp.tool()
def hand_track(project: str, block: int) -> dict[str, Any]:
    """手画遮罩跟踪（SAM 2）：每个提示帧画的形状当提示，从最早的提示帧往后、往前逐帧跟（形状跟着人变），结果登记成素材「手画N」，
    颜色块按它逐帧涂（可撤销）；提示帧本身用画的形状。返回任务号，用 job_wait 等；结果里有可疑帧段、证据图。只在用户要求时用。"""
    return _call(C().job, project, 'hand', {'block': block})


@mcp.tool()
def face_detect(project: str, box: int | None = None, render: bool = False) -> dict[str, Any]:
    """人脸涂绿·找脸（替代笔刷 + SAM 2 手画脸）：逐帧找脸（Mac 用系统自带 Vision，Windows 用 MediaPipe），连成每个人的轨迹（从左到右编号 1、2、3…），
    画面边上的半张脸按内侧边 + 全脸宽定中心，进出画自动外推到出画；结果写进工程「人脸」（每人默认都涂，可撤销）。
    box = 导出框编号：在这个框里加一块人脸颜色块（导出 Flow / H3 时脸涂好）；render = true：接着整幅出片（一键，见 face_render）。
    返回任务号，用 job_wait 等；结果里每个人的帧范围、被裁帧、自动进出画到第几帧。"""
    return _call(C().job, project, 'face', {'box': box, 'render': render})


@mcp.tool()
def face_get(project: str) -> dict[str, Any]:
    """人脸涂绿的现状：每个人（编号、涂不涂、帧范围、检测到的帧、全脸宽、被裁帧、边、关键帧、自动进出画、椭圆系数、首帧中心）。"""
    return _call(lambda: {'人': C().get('/face/paths', dir=project)['人']})


@mcp.tool()
def face_set(project: str, person: int | None = None, paint: bool | None = None, side: str = '', keys: list[list[Any]] | None = None,
             size: str = '', ellipse: dict[str, float] | None = None) -> dict[str, Any]:
    """改人脸涂绿（可撤销）：person = 第几个人（不给 = 全局，只改 size / ellipse）；paint = 涂 / 不涂（比如入画的键盘手不涂）；
    side = 自动 / 左 / 右 / 无（半张脸贴哪条边）；keys = 进出画关键帧 [[帧, 中心x, 中心y 或 null], ...]（[] 清掉回到自动）；
    size = 标准（宽 0.60、高 0.74、上移 0.08 × 脸框宽）/ 大（0.72/0.80/0.10，低头露额角的）；ellipse = {"宽","高","上移"} 细调。
    界面上用户点人切换涂不涂也是这个命令。"""
    return _call(C().cmd, project, 'face_set', {'person': person, 'paint': paint, 'side': side or None, 'keys': keys,
                                               'size': size or None, 'ellipse': ellipse})


@mcp.tool()
def face_render(project: str) -> dict[str, Any]:
    """人脸涂绿·整幅出片：按现在的设置把整条原片的脸涂成纯绿椭圆（直接改 YUV，脸外逐位不动），H.265 10 位 crf 4 slow、原片色彩标签、音轨原样
    → 工程/导出/ZB_日期_镜号绿脸NN.mp4（给 Kling 等用整条）。返回任务号，用 job_wait 等。不会提交任何生成平台。"""
    return _call(C().job, project, 'face_render')


@mcp.tool()
def block_remove(project: str, block: int) -> dict[str, Any]:
    """删掉颜色块。只在用户要求时用。"""
    return _call(C().cmd, project, 'block_remove', {'block': block})


@mcp.tool()
def key_set(project: str, block: int, frame: int, rect: list[float] | None = None) -> dict[str, Any]:
    """在第 frame 帧给颜色块打关键帧（已有就改）；rect 不给 = 用这一帧现在的位置。关键帧之间直线过渡。只在用户要求时用。"""
    return _call(C().cmd, project, 'key_set', {'block': block, 'frame': frame, 'rect': rect})


@mcp.tool()
def key_remove(project: str, block: int, frame: int) -> dict[str, Any]:
    """删掉颜色块第 frame 帧的关键帧（删光了就整段固定在最后那个位置）。只在用户要求时用。"""
    return _call(C().cmd, project, 'key_remove', {'block': block, 'frame': frame})


@mcp.tool()
def block_track(project: str, block: int, frame: int, x: float, y: float) -> dict[str, Any]:
    """给颜色块设跟踪点：在第 frame 帧、原片坐标 (x, y)（人脸、衣服上有纹理的地方）。引擎往前往后逐帧跟这个点，颜色块跟着平移，
    结果简化成关键帧写进颜色块（可撤销），跟踪没把握的帧记在 颜色块.跟踪.可疑。返回任务号，用 job_wait 等。只在用户要求时用。"""
    return _call(C().job, project, 'track', {'block': block, 'frame': frame, 'point': [x, y]})


@mcp.tool()
def export_plan(project: str, box: int, platform: str, in_frame: int | None = None, out_frame: int | None = None,
                max_sec: float | None = None, cuts: str = '') -> dict[str, Any]:
    """导出前看分段：platform = Flow（默认每段 ≤8 秒自动分段，重叠 2 秒）/ H3（默认整条）/ Seedance2.5（别名 SD2.5，默认整条）。
    cuts = 手动切分时间点秒数（如 "6" 或 "6, 14"：14s 视频填 "6" → 0–6s 与 6–14s；Flow 下自动留 2 秒重叠供光流平滑剪辑）；
    max_sec = 单段最长秒数（0 表示整条不切分；不填按平台默认）。返回每段帧范围、时长、平台时长、放大倍数、警告。"""
    return _call(C().get, '/export/plan', dir=project, box=box, platform=platform, in_frame=in_frame, out_frame=out_frame,
                 max_sec=max_sec, cuts=cuts)


@mcp.tool()
def export_run(project: str, box: int, platform: str, in_frame: int | None = None, out_frame: int | None = None,
               bitrate: str = '', max_sec: float | None = None, cuts: str = '') -> dict[str, Any]:
    """导出生成素材到 工程/导出/ZB_日期_镜号导出NN(_段).mp4：1080 竖/横，H.265 10 位 hvc1 BT.709，码率默认 80M（bitrate 可改），AAC 320k。
    cuts 可手动填切分时间点（如 "6" 或 "6, 14"）；max_sec 可指定单段最长秒数（0 = 整条不切分）。导出档案自动写进工程。返回任务号，用 job_wait 等。"""
    return _call(C().job, project, 'export', {'box': box, 'platform': platform, 'in_frame': in_frame,
                                              'out_frame': out_frame, 'bitrate': bitrate or None, 'max_sec': max_sec,
                                              'cuts': cuts or None})


@mcp.tool()
def proxy_build(project: str) -> dict[str, Any]:
    """生成（或重做）给 Mac 程序播放用的代理文件（ProRes 422 Proxy，8K 缩到 4K）。返回任务号。"""
    return _call(C().job, project, 'proxy')


@mcp.tool()
def history(project: str, n: int = 20) -> dict[str, Any]:
    """最近 n 条修改记录：版本、时间、来源（用户 / Claude / Codex）、命令、参数。"""
    return _call(lambda: {'history': C().get('/project/history', dir=project, n=n)})


@mcp.tool()
def patch_solve(project: str, patch: int = 0) -> dict[str, Any]:
    """一键求解第 patch 个补丁：认补丁（从导出素材生成的 → 已知几何：哪次导出哪一段、时间差、亚像素配准；否则老办法测量）→
    自动求解替换区（台阶形）、清晰度（模糊 / 锐化）、调色、Flow 多段交叉淡化，一次写进工程（可撤销）。返回任务号，用 job_wait 等；
    结果里有接缝可见度、最差一段、证据图路径。之后 render_samples 看难帧，满意再 render_full。"""
    return _call(C().job, project, 'solve', {'patch': patch})


@mcp.tool()
def measure_run(project: str, patch: int = 0, auto_apply: bool = True) -> dict[str, Any]:
    """测量第 patch 个补丁：起点（音频初值 + 画面复核）、空间映射、只改了黑块的前提、曝光突变、清晰度比、难帧。
    auto_apply=True 时把起点和变换直接填进补丁。返回任务号，用 job_wait 等结果。"""
    return _call(C().job, project, 'measure', {'patch': patch, 'auto_apply': auto_apply})


@mcp.tool()
def align_check(project: str) -> dict[str, Any]:
    """按当前设置核对时间对齐（每帧 ±3 帧比参照区）和清晰度比（不同锐化量）。返回任务号。"""
    return _call(C().job, project, 'align')


@mcp.tool()
def render_samples(project: str, frames: list[int] | None = None, steps: bool = False) -> dict[str, Any]:
    """先渲几帧样张（不给 frames 就取首、1/4、中、3/4、尾）。完成后用 frame_get 的 sample / diff 层看。
    steps=True：有工序时把每道工序之后的画面、工序的证据图也存下来（frame_get layer=step / evidence，op=工序编号）。返回任务号。"""
    return _call(C().job, project, 'samples', {'frames': frames, 'steps': steps})


@mcp.tool()
def render_full(project: str) -> dict[str, Any]:
    """出整条成片到 工程/成片/ZB_日期_镜号修复_V{n}.mp4（编码按工程「出片」设置，默认 H.265 10 位 80M）。返回任务号。"""
    return _call(C().job, project, 'full')


@mcp.tool()
def preview_render(project: str) -> dict[str, Any]:
    """出预览：和出成片同一套合成，硬件 HEVC 快速编码（1080p 几十秒），存 工程/缓存/预览/（只留最新一条）。
    给用户在界面「预览」层整段播一遍看（人工审核），不是交付。返回任务号。"""
    return _call(C().job, project, 'preview')


@mcp.tool()
def preview_get(project: str) -> dict[str, Any]:
    """最新预览（文件、用时、是不是按现在的合成设置出的）和审核记录（用户点「看过了，没问题」时记下，设置改过就旧了）。"""
    return _call(lambda: C().get('/project/preview', dir=project))


@mcp.tool()
def region_stroke_add(project: str, patch: int, stroke: dict[str, Any], frames: list[int] | None = None) -> dict[str, Any]:
    """替换区加减一笔：stroke = {"粗": 笔刷直径, "擦": false, "点": [[x, y], ...]}（原片像素；擦 = 从替换区减掉）；
    frames = [起, 止] 只改这几帧（头尾各 4 帧渐变），不给 = 整段。加的部分只在补丁画面里算；重新求解时保留。改完 preview_render 看。"""
    return _call(C().cmd, project, 'region_stroke_add', {'patch': patch, 'stroke': stroke, 'frames': frames})


@mcp.tool()
def region_stroke_clear(project: str, patch: int, frames: Any = '全部') -> dict[str, Any]:
    """清掉替换区修改：frames = "全部"（默认）/ null（只清整段的笔画）/ [起, 止]（只清这一段的）。"""
    return _call(C().cmd, project, 'region_stroke_clear', {'patch': patch, 'frames': frames})


@mcp.tool()
def job_status(job: str) -> dict[str, Any]:
    """任务状态：queued / running / done / failed / cancelled，进度，结果或错误，日志路径。"""
    return _call(C().get, f'/job/{job}')


@mcp.tool()
def job_wait(job: str, timeout: float = 600) -> dict[str, Any]:
    """等任务结束（最多 timeout 秒，上限 1800），返回最终状态；没等完就返回当前状态，再调一次接着等。"""
    return _call(C().wait, job, timeout)


@mcp.tool()
def job_cancel(job: str) -> dict[str, Any]:
    """取消排队中或正在跑的任务。"""
    return _call(C().post, f'/job/{job}/cancel', {})


@mcp.tool()
def frame_get(project: str, layer: str, n: int, roi: list[int] | None = None, max_side: int = 1600,
              patch: int = 0, seg: int = 0, op: int = 0, name: str = '') -> Image | dict[str, Any]:
    """取一帧图来看。layer：orig 原片 / patch 补丁原始帧（第 patch 个补丁第 seg 段的第 n 帧）/ sample 样张合成结果 /
    sample_orig 样张对应原片 / diff 样张和原片差（放大 4 倍的热图）/ export 导出文件（patch = 导出编号，seg = 第几段从 0 起，
    n 仍是原片帧号，roi 按导出画面坐标）/ step 第 op 道工序之后的画面 / evidence 第 op 道工序的证据图（name = 图名，不给取第一张；
    step、evidence 要先 render_samples(steps=True)）/ mask 遮罩素材叠在原片上（name = 素材名 或 素材名#对象，不用先渲样张）/
    paint 导出画面预览（patch = 导出框编号，0 = 第一个；按现在的颜色块涂好，不用先导出；roi 按导出画面坐标）/
    qc 审片的图（name = 审片目录/图名：接触表、接触表_新出现、接缝热力图、九宫格_帧号、九宫格/帧号_格号 原尺寸单格；n 随便给）。
    roi=[x,y,w,h] 原片坐标（只看局部，细节更清楚）。"""
    try:
        b = C().get('/frame', dir=project, layer=layer, n=n, roi=','.join(map(str, roi)) if roi else '',
                    max_side=max_side, patch=patch, seg=seg, op=op, name=name)
    except EngineError as e:
        return {'error': str(e)}
    return Image(data=b, format='png')


@mcp.tool()
def op_kinds(project: str = '') -> dict[str, Any]:
    """能用的工序（自带的 + 这个工程 工序/ 下的试验工序「工程:名」）：阶段、说明、每个参数的默认值和说明；还有 SAM 2 环境在不在。"""
    return _call(C().get, '/ops/kinds', dir=project)


@mcp.tool()
def op_add(project: str, kind: str, params: dict[str, Any] | None = None, name: str = '', index: int | None = None,
           note: str = '') -> dict[str, Any]:
    """加一道工序（合成按列表顺序做）：kind = 种类（op_kinds 里的），params = 参数（没给的用默认），index = 插到第几位（从 0 起，不给 = 最后），
    note = 为什么加（以后查案例用）。可撤销。"""
    return _call(C().cmd, project, 'op_add', {'kind': kind, 'params': params, 'name': name or None, 'index': index, 'note': note or None})


@mcp.tool()
def op_set(project: str, op: int, params: dict[str, Any] | None = None, replace: bool = False, enabled: bool | None = None,
           name: str = '', note: str | None = None) -> dict[str, Any]:
    """改第 op 号工序：params 合并进原参数（值为 null = 回到默认；replace=True 整个换掉），enabled 开关，name 改名，note 备注。可撤销。"""
    return _call(C().cmd, project, 'op_set', {'op': op, 'params': params, 'replace': replace, 'enabled': enabled,
                                              'name': name or None, 'note': note})


@mcp.tool()
def op_remove(project: str, op: int) -> dict[str, Any]:
    """删掉第 op 号工序。可撤销。"""
    return _call(C().cmd, project, 'op_remove', {'op': op})


@mcp.tool()
def op_move(project: str, op: int, index: int) -> dict[str, Any]:
    """把第 op 号工序挪到第 index 位（从 0 起）。可撤销。"""
    return _call(C().cmd, project, 'op_move', {'op': op, 'index': index})


@mcp.tool()
def op_trust(project: str, kind: str, sha256: str) -> dict[str, Any]:
    """确认信任试验工序「工程:名」当前的 Python 脚本哈希（渲染前必经人工确认）。
    必须先读取 工程/工序/名.py 完整代码审阅无害，向用户展示摘要与 sha256 并获用户明确同意后，传入 op_kinds 或 project_status 返回的 64 位 sha256。脚本修改后哈希改变须重新确认。"""
    return _call(C().post, '/ops/trust', {'dir': project, 'kind': kind, 'sha256': sha256, 'source': SOURCE})


@mcp.tool()
def asset_build(project: str, name: str, objects: list[str], crop: list[int], prompts: list[dict[str, Any]],
                picture: str = '原片', second_pass: Any = '自动', model: str = '大') -> dict[str, Any]:
    """遮罩跟踪（SAM 2）做一份遮罩素材，完成后自动登记（同名换成新的）。picture = 原片 / 补丁:名字（补丁按工程变换放到原片坐标上）；
    crop = [x, y, 宽, 高] 原片坐标（偶数，框住要跟踪的东西、留点余量）；objects = 对象名字；
    prompts = [{"对象": 名字或序号, "帧": n, "点": [[x,y]...], "排除": [[x,y]...], "框": [x0,y0,x1,y1]}]（原片坐标；同一对象可以在多帧给，
    动作大、形状变化的地方多给几帧）；second_pass = "自动"（每个提示帧的下一帧当第二遍提示）/ [帧号] / null；
    model = SAM 2.1 大 / 中 / 小（按遮罩难易选：边清楚、动作小的用小的，快）。返回任务号；
    结果里有每个对象的面积和可疑帧、证据图。之后 frame_get layer=mask 抽查。"""
    return _call(C().job, project, 'asset', {'name': name, 'params': {'画面': picture, '裁切': crop, '对象': objects, '提示': prompts,
                                                                       '第二遍': second_pass, '模型': model}})


@mcp.tool()
def asset_add(project: str, name: str, file: str, crop: list[int], objects: list[str], picture: str = '原片',
              note: str = '', scale: int = 1) -> dict[str, Any]:
    """登记已有的遮罩文件当素材：file = .npy，形状 (帧, 对象, 高, 宽) uint8，在原片 crop = [x,y,宽,高] 里；objects = 对象名字；
    picture = 在什么画面上做的（原片 / 补丁:名字）；scale = 遮罩比裁切小几倍（8K 上半分辨率跟踪的填 2）。文件留在原处。可撤销。"""
    return _call(C().cmd, project, 'asset_add', {'name': name, 'file': file, 'crop': crop, 'objects': objects, 'picture': picture,
                                                 'note': note or None, 'scale': scale})


@mcp.tool()
def asset_remove(project: str, name: str) -> dict[str, Any]:
    """去掉素材登记（文件不删；还有工序在用就不让去）。可撤销。"""
    return _call(C().cmd, project, 'asset_remove', {'name': name})


@mcp.tool()
def qc_run(project: str, video: str = '', old: str = '', regions: dict[str, list[int]] | None = None,
           frames: list[int] | None = None) -> dict[str, Any]:
    """审片：先看数字再看图。video = 要审的成片（不给 = 最新一版）；old = 旧版（不给 = 成片记录里的上一版；"无" = 不比）；
    regions = {名字: [x0,y0,x1,y1]} 另外要单独看的框（原片坐标，比如脸、前胸）；frames = 九宫格的 3 个帧号（不给 = 1/4、1/2、3/4）。
    量：跳变（去运动纹理残差比原片突出）、漂移（8 帧累计亮度 / 偏色）、抖动（逐帧来回闪）、动作对不上（补丁冻住、跟丢）、
    接缝（两侧差：整段偏差、一时冒出来、动的东西压在接缝上；成片接缝修整工程对底片比）、越界改动（替换区外改了）、
    和旧版：改动图（3 色阶块）+ 三分类（新出现 / 两版都有 / 消失，只追新出现的）、九宫格原尺寸格。每版按它出片时的工程设置量。
    成片接缝修整工程另外量原来的四项验收（质检）。返回任务号，job_wait 等；结果「审片」是总览（摘要、可疑 ≤12 条、必查帧、三分类、改动图、九宫格可疑格、图名）。
    细节用 qc_get，图用 frame_get(layer="qc", name="审片目录/图名")。1080p 300 帧约 1–2 分钟，4K 约 10–15 分钟。"""
    a = {'video': video or None, 'old': old or None}
    if regions: a['regions'] = regions
    if frames: a['frames'] = frames
    return _call(C().job, project, 'qc', a)


@mcp.tool()
def qc_get(project: str, run: str, part: str = '总览', frames: list[int] | None = None, region: str = '') -> dict[str, Any]:
    """取一次审片的细节数字（run = qc_run 结果里的「审片」）。part：总览 / 可疑（全部）/ 三分类（全部）/ 改动图 / 曲线（region 区域，
    frames 帧号；不给 = 可疑峰值前后：纹理残差、帧差、带符号残差，这版 / 原片 / 旧版并排）/ 接缝（每段位置、整段中位、最大偏离在第几帧）/
    九宫格（27 格的数）/ 提示（接缝纹理，只作参考）/ 事件（合并前的原始事件）/ 必查帧 / 门槛。"""
    return _call(C().get, '/qc/get', dir=project, run=run, part=part, frames=','.join(map(str, frames or [])), region=region)


@mcp.tool()
def reference_build(project: str, name: str, file: str, crop: list[int], scale: str = '自动', decode: str = '标准') -> dict[str, Any]:
    """做「参考片」素材（补丁已在别处合成好、只有成片和底片时）：底片 file 缩到原片大小，在 crop = [x,y,宽,高]（原片坐标，偶数）里缓存 原片−参考片。
    scale = 自动（在没改过的地方比 area / lanczos / bicubic / spline 取差最小）或指定；decode = 标准（BT.709 全色度插值）/ 默认（ffmpeg 默认，复现第21镜 V8 时用）。
    8K 底片约 5 分钟。返回任务号。之后可 region_infer 反推替换区。"""
    return _call(C().job, project, 'asset', {'name': name, 'params': {'种类': '参考片', '文件': file, '裁切': crop, '缩放': scale, '解码': decode}})


@mcp.tool()
def key_build(project: str, name: str, screen: Any = '自动', low: float = 0.05, high: float | None = None, preblur: float | None = None,
              solid: list[str] | None = None, solid_shrink: int = 6) -> dict[str, Any]:
    """抠绿幕（Fusion Studio 的 Delta Keyer，没开会以安静模式自动开）：原片 = 绿幕素材，结果是「抠像」素材（EXR 序列）。
    screen = 幕色 "自动"（头几帧里纯绿像素的中位数）或 [R,G,B] 0–1；low = LowThreshold（0.05 去背景残留）；
    solid = 实心遮罩（人物核心，SAM 遮罩素材 ["素材名#对象"...]，往里收 solid_shrink 像素；SolidReplaceMode=Source，不把绿衣服洗灰）。
    之后 param_set 出片 = {"方式":"透明","抠像":name,"边缘仿色":0.97,"透明度重映射":null 或 [0.4,0.8],"ProRes":"4444"} → 样张 → 出成片（.mov 带透明通道）。
    绿衣服贴着绿幕的人 Delta Keyer 处理不好，告诉用户。返回任务号。"""
    return _call(C().job, project, 'asset', {'name': name, 'params': {'种类': '抠像', '幕色': screen, '低阈': low, '高阈': high, '预模糊': preblur,
                                                                       '实心遮罩': solid or [], '实心内缩': solid_shrink}})


@mcp.tool()
def region_infer(project: str, name: str, reference: str, exclude: list[list[int]] | None = None) -> dict[str, Any]:
    """从参考片素材反推替换区（静态遮罩素材，对象「替换区」）：每 8 帧投票，61px 均值差 > 1 色阶的过半 → 闭运算、填洞、最大连通块。
    exclude = [[x0,y0,x1,y1], ...] 原片坐标，别的人物、地板这些不算。用户给了遮罩就用 asset_add 登记他的。返回任务号。"""
    return _call(C().job, project, 'asset', {'name': name, 'params': {'种类': '替换区反推', '参考片': reference, '排除': exclude or []}})


@mcp.tool()
def project_pack(project: str) -> dict[str, Any]:
    """打包交接：工程外的原片、音频、素材拷进工程文件夹（原片/、音频/、素材外部/），路径改到里面，写 交接说明.md。
    之后整个工程文件夹拷给团队成员，他在自己电脑的视频修复工具里打开就能接着做（撤销历史、日志都在）。可撤销（拷进来的文件不删）。返回任务号。"""
    return _call(C().job, project, 'pack')


@mcp.tool()
def engine_help() -> dict[str, Any]:
    """引擎现在能做的全部事（从正在跑的引擎实时取）：工程命令（名字、参数、说明）、任务种类和参数。
    软件升级后这个窗口里没有专门工具的新命令、新参数，查这里，再用 engine_cmd / engine_job 发。"""
    return _call(C().get, '/help')


@mcp.tool()
def engine_cmd(project: str, cmd: str, args: dict[str, Any] | None = None, base_rev: int | None = None) -> dict[str, Any]:
    """通用转发：发任意工程命令（engine_help 里的「命令」），和专门工具一样走单写入者、记来源、可撤销。
    有专门工具的优先用专门工具；这个用在新加的命令或新参数上。导出框、颜色块仍然只在用户要求时改。"""
    if cmd in INTERNAL_CMDS: return {'error': f'「{cmd}」是任务跑完后引擎自己记账用的，不能直接发'}
    return _call(C().cmd, project, cmd, args or {}, base_rev)


@mcp.tool()
def engine_job(project: str, type: str, args: dict[str, Any] | None = None) -> dict[str, Any]:
    """通用转发：交任意任务（engine_help 里的「任务」），返回任务号，用 job_wait 等。不会提交任何生成平台。"""
    return _call(C().job, project, type, args or {})


def _heartbeat_loop(sleep=None):
    """每 40 秒报一次「在线」，界面上显示哪些智能体连着。只在引擎开着时报，不替智能体开引擎：以前探一次就自动开，
    App 退出时关掉的引擎不到一分钟又被开起来（12-15 改）。真要干活时（调工具）照旧自动开。"""
    import time
    sleep = sleep or time.sleep
    hb = None
    while True:
        try:
            if hb is None: hb = Client(SOURCE, autostart=False)
            hb.get('/mcp/ping')
        except Exception:
            hb = None
        sleep(40)


def main():
    import threading
    threading.Thread(target=_heartbeat_loop, daemon=True).start()
    mcp.run()


if __name__ == '__main__':
    main()
