"""工序：合成时在「矩形替换 + 调色」之外按顺序加的处理（0.5 起）。

工程里「工序」是一个列表，合成（compose.任务）按列表顺序执行。每道工序：
  {"编号": 3, "种类": "盖回原片", "参数": {...}, "名字": "盖回头手话筒", "停用": false, "备注": "...", "来源": "Claude"}
种类：
- 软件自带的（这个包里，见 KINDS）
- 试验工序「工程:名」 = 工程文件夹里 工序/名.py，写法和自带的一样（定义一个继承 Op 的类 工序）；用过、用户认可，
  第二次再遇到同类情况就转正搬进这里，补单元测试、这一镜进回归库
阶段（类属性，决定在哪一步调用）：
- 替换区：任务建好后改补丁的替换区（alpha），准备() 里做
- 补丁：每帧在补丁混合进原片之前改补丁画面：补丁(P, oc, p, n) → p
- 合成后：每帧混合之后改结果：处理(oc, out, n) → out
要整片先过一遍的（比如校正场要前后平滑），写 预扫()：在 任务.prepare() 最后按顺序调用。
任务.trace 不是 None 时（样张带「步骤」），处理/补丁里可以往 self.证据图 放 {名字: 图（工作区大小）} 给智能体和用户看。

遮罩、空镜头这类先做好的东西是「素材」（assets.py），工序参数里用「素材名#对象」引用（对象可以写序号或名字）。
"""
import ast, datetime, hashlib, importlib.util, json, os

from .. import plat

KINDS = {}


def register(cls):
    KINDS[cls.种类] = cls
    return cls


class OpError(Exception): pass


class Op:
    种类 = ''
    阶段 = '合成后'
    说明 = ''
    参数说明 = {}          # 名字: (默认值, 说明)；默认值 None 也算一项（不设就不做）

    def __init__(self, cfg, T):
        self.cfg, self.T = cfg, T
        self.编号 = cfg.get('编号')
        self.p = {k: v[0] for k, v in self.参数说明.items()}
        self.p.update(cfg.get('参数') or {})
        self.证据图 = None

    # 下面几个按阶段覆盖
    def 准备(self): pass
    def 预扫(self): pass
    def 补丁(self, P, oc, p, n): return p
    def 处理(self, oc, out, n): return out

    # ---------- 工具 ----------
    def patch(self, name=None):
        """按名字找补丁（参数「补丁」）；不给就是第一个（启用的）补丁。"""
        name = name if name is not None else self.p.get('补丁')
        if name is None: return self.T.patches[0]
        for P in self.T.patches:
            if P.name == name: return P
        raise OpError(f'工序 {self.编号}（{self.种类}）：没有叫「{name}」的补丁（现有 {[P.name for P in self.T.patches]}）')

    def mask(self, ref):
        return self.T.assets.mask(ref)

    def evidence(self, **imgs):
        if self.T.trace is not None: self.证据图 = imgs


def check_params(kind_cls, params):
    bad = set(params or {}) - set(kind_cls.参数说明)
    if bad: raise OpError(f'「{kind_cls.种类}」没有这些参数：{sorted(bad)}（可用：{list(kind_cls.参数说明)}）')


def code_file(kind, proj_dir):
    """试验工序的代码文件（工程:名 → 工程/工序/名.py）；自带的返回 None。"""
    if not kind.startswith('工程:'): return None
    sub = kind[3:]
    if not sub or sub in ('.', '..') or '..' in sub or any(c in sub for c in ('/', '\\', '\0', '\n', '\r')):
        raise OpError(f'试验工序名字不合法：{kind}')
    ops_root = os.path.realpath(os.path.join(proj_dir, '工序'))
    target = os.path.realpath(os.path.join(ops_root, sub + '.py'))
    if not target.startswith(ops_root + os.sep):
        raise OpError(f'试验工序路径越界：{kind}')
    return os.path.join(proj_dir, '工序', sub + '.py')


def _inspect_kind_file(f, kind):
    """静态读取试验工序的类属性（阶段、说明、参数说明），不导入、不执行模块代码。"""
    if not os.path.exists(f): raise OpError(f'试验工序的代码不存在：{f}')
    with open(f, encoding='utf-8') as fh:
        tree = ast.parse(fh.read(), filename=f)
    cls_node = next((n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == '工序' and n.bases), None)
    if cls_node is None:
        raise OpError(f'{f} 里要有一个继承 xiufu.ops.Op 的类，叫「工序」')
    info = {'种类': kind, '阶段': Op.阶段, '说明': Op.说明, '参数说明': {}}
    for stmt in cls_node.body:
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            k, val_node = stmt.targets[0].id, stmt.value
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            k, val_node = stmt.target.id, stmt.value
        else:
            continue
        if k in ('阶段', '说明', '参数说明'):
            try:
                v = ast.literal_eval(val_node)
            except (ValueError, TypeError, SyntaxError) as e:
                raise OpError(f'{f} 的 {k} 要用常量字面量定义：{e}')
            if k == '参数说明':
                if not isinstance(v, dict): raise OpError(f'{f} 的 参数说明 要是字典')
                info['参数说明'] = v
            else:
                info[k] = str(v)
    return info


def stage_of(kind, proj_dir=None):
    """取工序阶段（试验工序走静态 AST 解析，打开工程核查状态时不执行代码）。"""
    _load_builtin()
    if kind in KINDS: return KINDS[kind].阶段
    f = code_file(kind, proj_dir) if proj_dir else None
    if not f: raise OpError(f'没有这种工序：{kind}（自带的有 {list(KINDS)}；试验工序写「工程:名」，代码放 工程/工序/名.py）')
    return _inspect_kind_file(f, kind)['阶段']


def _trust_path():
    return os.environ.get('XIUFU_TRUST_FILE') or os.path.join(plat.state_dir(), 'trusted_ops.json')


def _load_trusted():
    try:
        with open(_trust_path(), encoding='utf-8') as f:
            d = json.load(f)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def is_trusted(path, digest=None):
    h = digest or (sha256(path) if os.path.isfile(path) else None)
    return bool(h and h in _load_trusted())


def trust_file(path, expected_sha256=None, source='Peter'):
    """确认信任一份试验工序脚本当前的 sha256（存本机 Application Support，不存工程文件防交接包伪造）。"""
    if not os.path.isfile(path):
        raise OpError(f'试验工序的代码不存在：{path}')
    h = sha256(path)
    if expected_sha256 and expected_sha256 != h:
        raise OpError(f'试验工序脚本哈希不匹配（期望 {expected_sha256}，当前 {h}），请重新核查代码后再确认')
    tp = _trust_path()
    td = os.path.dirname(tp)
    if td:
        os.makedirs(td, mode=0o700, exist_ok=True)
        try: os.chmod(td, 0o700)
        except OSError: pass
    reg = _load_trusted()
    reg[h] = {'file': os.path.abspath(path), 'time': datetime.datetime.now().strftime('%Y-%m-%d %H:%M:%S'), 'source': source}
    tmp = tp + '.tmp'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        json.dump(reg, f, ensure_ascii=False, indent=1)
    os.replace(tmp, tp)
    return {'sha256': h, '文件': os.path.abspath(path), '已信任': True}


def inspect_kind(kind, proj_dir=None):
    """静态检查工序种类与参数说明（试验工序不导入、不执行代码）。"""
    _load_builtin()
    if kind in KINDS:
        c = KINDS[kind]
        return {'种类': kind, '阶段': c.阶段, '说明': c.说明, '参数说明': c.参数说明, '试验': False}
    f = code_file(kind, proj_dir) if proj_dir else None
    if not f:
        raise OpError(f'没有这种工序：{kind}（自带的有 {list(KINDS)}；试验工序写「工程:名」，代码放 工程/工序/名.py）')
    info = _inspect_kind_file(f, kind)
    h = sha256(f)
    return dict(info, 试验=True, 文件=f, sha256=h, 已信任=is_trusted(f, h))


def load_kind(kind, proj_dir=None):
    _load_builtin()
    if kind in KINDS: return KINDS[kind]
    f = code_file(kind, proj_dir) if proj_dir else None
    if not f: raise OpError(f'没有这种工序：{kind}（自带的有 {list(KINDS)}；试验工序写「工程:名」，代码放 工程/工序/名.py）')
    if not os.path.exists(f): raise OpError(f'试验工序的代码不存在：{f}')
    # 文件只读一次：核对哈希和执行用同一份字节。以前核对完再让 importlib 重新读文件，
    # 中间被换了内容（工程在共享盘上、同步软件正在写）就会执行没核对过的代码（12-15）
    with open(f, 'rb') as fh: src = fh.read()
    h = hashlib.sha256(src).hexdigest()
    if not is_trusted(f, h):
        raise OpError(f'试验工序「{kind}」脚本尚未确认信任（sha256: {h}）：请先核查 {f} 代码，在界面点「信任脚本」或确认哈希后调 op_trust')
    spec = importlib.util.spec_from_file_location('xiufu_试验工序_' + hashlib.sha1(f.encode()).hexdigest()[:8], f)
    m = importlib.util.module_from_spec(spec)
    exec(compile(src, f, 'exec'), m.__dict__)
    cls = getattr(m, '工序', None)
    if not (isinstance(cls, type) and issubclass(cls, Op)):
        raise OpError(f'{f} 里要有一个继承 xiufu.ops.Op 的类，叫「工序」')
    cls.种类 = kind
    return cls


def sha256(path):
    with open(path, 'rb') as f: return hashlib.sha256(f.read()).hexdigest()


def build(cfg, T):
    """合成设置里的工序（compose_cfg 已去掉停用的）→ Op 实例列表。"""
    out = []
    for c in cfg.get('工序') or []:
        cls = load_kind(c['种类'], cfg.get('工程'))
        check_params(cls, c.get('参数'))
        out.append(cls(c, T))
    return out


def describe(proj_dir=None):
    """所有能用的工序：自带的 + 这个工程 工序/ 下的试验工序（只列文件，静态读说明，不执行）。"""
    _load_builtin()
    res = [{'种类': k, '阶段': c.阶段, '说明': c.说明, '参数': {n: {'默认': d, '说明': s} for n, (d, s) in c.参数说明.items()}}
           for k, c in KINDS.items()]
    d = os.path.join(proj_dir, '工序') if proj_dir else None
    if d and os.path.isdir(d):
        for f in sorted(os.listdir(d)):
            if f.endswith('.py') and not f.startswith('.'):
                kind = '工程:' + f[:-3]
                try:
                    fp = code_file(kind, proj_dir)
                    c = _inspect_kind_file(fp, kind)
                    h = sha256(fp)
                    res.append({'种类': c['种类'], '阶段': c['阶段'], '说明': c['说明'], '试验': True,
                                '文件': fp, 'sha256': h, '已信任': is_trusted(fp, h),
                                '参数': {n: {'默认': dv, '说明': s} for n, (dv, s) in c['参数说明'].items()}})
                except Exception as e:
                    res.append({'种类': kind, '试验': True, '错误': f'{type(e).__name__}: {e}'})
    return res


_loaded = False


def _load_builtin():
    global _loaded
    if _loaded: return
    _loaded = True
    from . import feather, lowfreq, erase, keep, recolor, seamfix  # noqa: F401  导入即登记
