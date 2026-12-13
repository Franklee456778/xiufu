"""旧设置单（01-项目/打补丁 的 合成.py 用的 设置单.py）→ 工程文件。

补丁按命名规则复制进工程；其余参数原样写进 project.json（元组变列表，数值不变）。
叠回原片的旧镜头记「叠加位深 8」，保证和旧脚本出的片一样（第16镜原片是 8 位）。
安全策略：默认用纯静态 AST 解析常量字面量与基础算术，不执行任意 Python 代码；
只有遇到含动态调用的旧脚本且人工核查确认安全后，才可显式传 allow_exec=True。
"""
import ast, json, operator, runpy

from .project import Project, ProjectError

_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_BIN = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod}


def _plain(v):
    return json.loads(json.dumps(v, ensure_ascii=False))


def _eval_ast(node, env):
    if isinstance(node, ast.Constant):
        return node.value
    if isinstance(node, ast.Name):
        if node.id in env:
            return env[node.id]
        raise ProjectError(f'设置单第 {node.lineno} 行引用了未知变量「{node.id}」')
    if isinstance(node, ast.Tuple):
        return tuple(_eval_ast(x, env) for x in node.elts)
    if isinstance(node, ast.List):
        return [_eval_ast(x, env) for x in node.elts]
    if isinstance(node, ast.Set):
        return {_eval_ast(x, env) for x in node.elts}
    if isinstance(node, ast.Dict):
        if any(k is None for k in node.keys):
            raise ProjectError(f'设置单第 {node.lineno} 行含有字典解包，请改写成普通字典或核查安全后传 allow_exec=True')
        return {_eval_ast(k, env): _eval_ast(v, env) for k, v in zip(node.keys, node.values)}
    if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
        v = _eval_ast(node.operand, env)
        if not isinstance(v, (int, float)):
            raise ProjectError(f'设置单第 {node.lineno} 行一元运算类型不合法')
        return _UNARY[type(node.op)](v)
    if isinstance(node, ast.BinOp) and type(node.op) in _BIN:
        a, b = _eval_ast(node.left, env), _eval_ast(node.right, env)
        if isinstance(node.op, ast.Mult) and isinstance(a, (str, bytes, list, tuple)) and isinstance(b, int) and b > 10000:
            raise ProjectError(f'设置单第 {node.lineno} 行重复倍数过大：{b}')
        if isinstance(node.op, ast.Mult) and isinstance(b, (str, bytes, list, tuple)) and isinstance(a, int) and a > 10000:
            raise ProjectError(f'设置单第 {node.lineno} 行重复倍数过大：{a}')
        return _BIN[type(node.op)](a, b)
    raise ProjectError(
        f'设置单第 {getattr(node, "lineno", "?")} 行含有动态代码（{type(node).__name__}），默认静态解析拒绝执行；'
        '请先人工审阅该文件确认无害后，再显式传 allow_exec=True（命令行加 --allow-exec）'
    )


def load_settings_dict(settings_py, allow_exec=False):
    if allow_exec:
        ns = runpy.run_path(settings_py)
        if '设置' not in ns or not isinstance(ns['设置'], dict):
            raise ProjectError(f'设置单里没有「设置」字典：{settings_py}')
        return ns['设置']
    try:
        with open(settings_py, encoding='utf-8') as f:
            tree = ast.parse(f.read(), filename=settings_py)
    except (OSError, SyntaxError) as e:
        raise ProjectError(f'读不了设置单 {settings_py}：{e}')
    env = {'True': True, 'False': False, 'None': None}
    for stmt in tree.body:
        if isinstance(stmt, ast.Expr) and isinstance(stmt.value, ast.Constant):
            continue
        if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
            env[stmt.targets[0].id] = _eval_ast(stmt.value, env)
        elif isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name) and stmt.value is not None:
            env[stmt.target.id] = _eval_ast(stmt.value, env)
        else:
            raise ProjectError(
                f'设置单第 {getattr(stmt, "lineno", "?")} 行含有非赋值动态语句（{type(stmt).__name__}），默认拒绝执行；'
                '请先人工审阅该文件确认无害后，再显式传 allow_exec=True（命令行加 --allow-exec）'
            )
    if '设置' not in env or not isinstance(env['设置'], dict):
        raise ProjectError(f'设置单里没有「设置」字典：{settings_py}')
    return env['设置']


def import_settings(settings_py, dir, source='Peter', date=None, shot=None, allow_exec=False):
    cfg = load_settings_dict(settings_py, allow_exec=allow_exec)
    P = Project.create(dir, cfg['原片'], shot=shot, source=source)
    if cfg.get('帧数') and cfg['帧数'] != P.data['原片']['帧数']:
        print(f'⚠ 设置单帧数 {cfg["帧数"]}，原片实际 {P.data["原片"]["帧数"]} 帧')
    for p in cfg['补丁']:
        P.apply('patch_import', {'files': [s['文件'] for s in p['段']], 'name': p['名字'],
                                 'starts': [s['起点'] for s in p['段']], 'date': date}, source)
    out = _plain(cfg['出片'])
    if out['方式'] == '叠回原片': out.setdefault('叠加位深', 8)
    top = {'工作区': _plain(cfg['工作区']), '像素中心': cfg.get('像素中心', 0.5), '出片': out}
    P.apply('settings_apply', {'top': top, 'patches': [_plain({k: v for k, v in p.items() if k not in ('名字', '段')})
                                                       for p in cfg['补丁']], 'settings': settings_py}, source)
    return P
