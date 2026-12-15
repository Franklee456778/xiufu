"""连接智能体（MCP）：一键直连 Claude Code / Codex / Gemini CLI / Cursor / Claude Desktop 等。

- 固定入口 ~/Library/Application Support/视频修复工具/bin/xiufu：Mac 程序每次启动都写一遍（指向程序包里的引擎），
  程序挪了位置、升级了也不用重新连
- Claude Code：有 claude 命令就 `claude mcp add --scope user xiufu -e XIUFU_SOURCE=Claude -- 入口 mcp`；
  没有就改 ~/.claude.json 的 mcpServers.xiufu（先备份成 .claude.json.bak-xiufu-时间）
- Codex：改 ~/.codex/config.toml 的 [mcp_servers.xiufu] 一节（先备份；有这一节就换掉，没有就加在末尾）
- Gemini CLI：有 gemini 命令就优先调 `gemini mcp add` 或改 ~/.gemini/settings.json 的 mcpServers.xiufu（先备份）
- Cursor：改 ~/.cursor/mcp.json 的 mcpServers.xiufu（先备份）
- Claude Desktop：改 ~/Library/Application Support/Claude/claude_desktop_config.json 的 mcpServers.xiufu（先备份）
- Windows：固定入口 %LOCALAPPDATA%\\视频修复工具\\bin\\xiufu.exe（Windows 版的程序负责放，见 Windows版方案 第 3 节打包）；
  Claude Desktop 的配置在 %APPDATA%\\Claude\\claude_desktop_config.json；其余几个都在用户目录下，和 Mac 同名
- 先 plan() 给人看状态、要写什么、如果自动连接失败怎么手动配置；点直连就 apply()
用法：xiufu connect [--show] [claude|codex|gemini|cursor|claude_desktop|all]
"""
import datetime, json, os, re, shutil, subprocess

from . import plat

ENTRY = os.path.join(plat.state_dir(), 'bin', plat.exe_name('xiufu'))

TARGETS = (
    ('Claude Code', 'claude', 'Claude'),
    ('Codex', 'codex', 'Codex'),
    ('Gemini CLI', 'gemini', 'Gemini'),
    ('Cursor', 'cursor', 'Cursor'),
    ('Claude Desktop', 'claude_desktop', 'ClaudeDesktop'),
)


def _home(p):
    return os.path.expanduser(p)


def claude_cli():
    if plat.IS_WIN:
        cands = (shutil.which('claude'), _home('~/.local/bin/claude.exe'), _home('~/.claude/local/claude.cmd'))
    else:
        cands = (shutil.which('claude'), _home('~/.claude/local/claude'), '/opt/homebrew/bin/claude', '/usr/local/bin/claude')
    for p in cands:
        if p and os.path.exists(p): return p
    return None


def gemini_cli():
    for p in ((shutil.which('gemini'),) if plat.IS_WIN else (shutil.which('gemini'), '/opt/homebrew/bin/gemini', '/usr/local/bin/gemini')):
        if p and os.path.exists(p): return p
    return None


def _win_msix_claude():
    """微软商店 / MSIX 装的 Claude Desktop 把 %APPDATA% 重定向到自己的包目录里。返回那个包目录（没有 = None）。"""
    import glob
    pk = glob.glob(os.path.join(os.environ.get('LOCALAPPDATA') or _home('~/AppData/Local'), 'Packages', 'Claude_*'))
    return sorted(pk)[0] if pk else None


def claude_desktop_configs():
    """Claude Desktop 可能读的配置文件（第一个是主的）。Windows：MSIX 版的包目录里那份 + 普通安装版的 %APPDATA% 那份。"""
    if plat.IS_WIN:
        normal = os.path.join(os.environ.get('APPDATA') or _home('~/AppData/Roaming'), 'Claude', 'claude_desktop_config.json')
        msix = _win_msix_claude()
        return ([os.path.join(msix, 'LocalCache', 'Roaming', 'Claude', 'claude_desktop_config.json')] if msix else []) + [normal]
    return [_home('~/Library/Application Support/Claude/claude_desktop_config.json')]


def claude_desktop_config():
    return claude_desktop_configs()[0]


def _app_installed(mac_app, win_dir):
    if plat.IS_WIN:
        return os.path.isdir(os.path.join(os.environ.get('LOCALAPPDATA') or _home('~/AppData/Local'), *win_dir))
    return os.path.isdir(mac_app)


def codex_block(entry=ENTRY):
    return f'[mcp_servers.xiufu]\ncommand = {json.dumps(entry, ensure_ascii=False)}\nargs = ["mcp"]\nenv = {{ XIUFU_SOURCE = "Codex" }}\n'


def json_snippet(entry=ENTRY, source='Claude', with_type=False):
    cfg = {'command': entry, 'args': ['mcp'], 'env': {'XIUFU_SOURCE': source}}
    if with_type: cfg = {'type': 'stdio', **cfg}
    return cfg


def _read_json_server(path):
    try:
        with open(path, encoding='utf-8-sig') as f:
            return json.load(f).get('mcpServers', {}).get('xiufu')
    except (OSError, ValueError, AttributeError):
        return None


def _write_json_server(path, server_cfg):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    d = {}
    if os.path.exists(path):
        txt = open(path, encoding='utf-8-sig').read().strip()     # utf-8-sig：Windows 记事本存的带 BOM
        if txt:
            try:
                d = json.loads(txt)
            except ValueError as e:
                raise RuntimeError(f'现有配置文件 JSON 格式损坏（{path}）：{e}。请按下方手动步骤检查修复后再试。')
            if not isinstance(d, dict):
                raise RuntimeError(f'现有配置文件顶层不是 JSON 对象（{path}），请按手动步骤合并。')
    b = _backup(path)
    ms = d.setdefault('mcpServers', {})
    if not isinstance(ms, dict):
        raise RuntimeError(f'{path} 中的 mcpServers 字段不是对象，请按手动步骤检查。')
    ms['xiufu'] = server_cfg
    _write_text(path, json.dumps(d, ensure_ascii=False, indent=2))
    return b


def plan(entry=ENTRY):
    """返回所有支持智能体的直连状态、自动写入预览与手动兜底流程。"""
    out = {'入口': {'文件': entry, '在': os.path.exists(entry)}}

    # 1. Claude Code
    cli = claude_cli()
    cj = _home('~/.claude.json')
    cur = _read_json_server(cj)
    want_cc = json_snippet(entry, 'Claude', with_type=True)
    cc_cmd = f'claude mcp add --scope user xiufu -e XIUFU_SOURCE=Claude -- "{entry}" mcp'
    out['Claude Code'] = {
        '标识': 'claude',
        '简称': 'Claude',
        '已连好': bool(cur and cur.get('command') == entry),
        '已安装': bool(cli or os.path.exists(cj) or os.path.isdir(_home('~/.claude'))),
        '配置文件': cj,
        '做法': f'运行：{cli} mcp add --scope user xiufu -e XIUFU_SOURCE=Claude -- "{entry}" mcp' if cli
                else f'改 {cj}：mcpServers.xiufu = {json.dumps(want_cc, ensure_ascii=False)}（先备份）',
        '手动步骤': f'1) 在终端运行：\n   {cc_cmd}\n2) 或打开 {cj}，在 "mcpServers" 下加入 "xiufu": {json.dumps(want_cc, ensure_ascii=False)}\n3) 新开一个 Claude Code 会话即可调用 xiufu 工具。',
    }

    # 2. Codex
    ct = _home('~/.codex/config.toml')
    txt = open(ct, encoding='utf-8').read() if os.path.exists(ct) else ''
    blk = codex_block(entry)
    out['Codex'] = {
        '标识': 'codex',
        '简称': 'Codex',
        '已连好': blk.strip() in txt,
        '已安装': bool(shutil.which('codex') or os.path.isdir(_home('~/.codex'))),
        '配置文件': ct,
        '做法': f'{"改" if txt else "新建"} {ct}：{"换掉" if "[mcp_servers.xiufu]" in txt else "末尾加上"}\n{blk}（先备份）',
        '手动步骤': f'1) 打开（或新建）{ct}\n2) 粘贴以下配置段并保存：\n{blk.strip()}\n3) 重启或新开 Codex 窗口即可生效。',
    }

    # 3. Gemini CLI
    gj = _home('~/.gemini/settings.json')
    gcur = _read_json_server(gj)
    want_gm = json_snippet(entry, 'Gemini', with_type=False)
    gcli = gemini_cli()
    out['Gemini CLI'] = {
        '标识': 'gemini',
        '简称': 'Gemini',
        '已连好': bool(gcur and gcur.get('command') == entry),
        '已安装': bool(gcli or os.path.isdir(_home('~/.gemini'))),
        '配置文件': gj,
        '做法': f'写入 {gj}：mcpServers.xiufu = {json.dumps(want_gm, ensure_ascii=False)}（先备份）',
        '手动步骤': f'1) 打开（或新建）{gj}\n2) 在顶层 JSON 的 "mcpServers" 中加入：\n   "xiufu": {json.dumps(want_gm, ensure_ascii=False)}\n3) 重新运行 gemini 即可识别 xiufu MCP。',
    }

    # 4. Cursor
    cur_j = _home('~/.cursor/mcp.json')
    ccur = _read_json_server(cur_j)
    want_cur = json_snippet(entry, 'Cursor', with_type=False)
    out['Cursor'] = {
        '标识': 'cursor',
        '简称': 'Cursor',
        '已连好': bool(ccur and ccur.get('command') == entry),
        '已安装': bool(os.path.isdir(_home('~/.cursor')) or _app_installed('/Applications/Cursor.app', ('Programs', 'cursor'))),
        '配置文件': cur_j,
        '做法': f'写入 {cur_j}：mcpServers.xiufu = {json.dumps(want_cur, ensure_ascii=False)}（先备份）',
        '手动步骤': f'1) 在 Cursor Settings → MCP，或直接编辑 {cur_j}\n2) 在 "mcpServers" 中加入：\n   "xiufu": {json.dumps(want_cur, ensure_ascii=False)}\n3) 在 Cursor MCP 列表中点刷新即可变成绿灯。',
    }

    # 5. Claude Desktop
    cd_j = claude_desktop_config()
    cdcur = _read_json_server(cd_j)
    want_cd = json_snippet(entry, 'ClaudeDesktop', with_type=False)
    out['Claude Desktop'] = {
        '标识': 'claude_desktop',
        '简称': 'Claude桌面',
        '已连好': bool(cdcur and cdcur.get('command') == entry),
        '已安装': bool(os.path.exists(cd_j) or _app_installed('/Applications/Claude.app', ('AnthropicClaude',)) or (plat.IS_WIN and _win_msix_claude())),
        '配置文件': cd_j,
        '做法': f'写入 {cd_j}：mcpServers.xiufu = {json.dumps(want_cd, ensure_ascii=False)}（先备份）',
        '手动步骤': f'1) 打开 Claude Desktop → Settings → Developer → Edit Config（{cd_j}）\n2) 在 "mcpServers" 中加入：\n   "xiufu": {json.dumps(want_cd, ensure_ascii=False)}\n3) 重启 Claude Desktop 即可。',
    }

    connected = [name for name, _, _ in TARGETS if out[name]['已连好']]
    short_connected = [out[name]['简称'] for name, _, _ in TARGETS if out[name]['已连好']]
    generic = {'mcpServers': {'xiufu': json_snippet(entry, 'Agent', with_type=False)}}
    out['摘要'] = {
        '已连数量': len(connected),
        '已连列表': connected,
        '已连简称': short_connected,
        '通用命令': f'"{entry}" mcp',
        '通用JSON': json.dumps(generic, ensure_ascii=False, indent=2),
    }
    return out


def _write_text(path, text):
    """原子地写配置文件，权限照原文件（~/.claude.json、Claude Desktop 的配置是 0600，里面有账号信息）；新建的给 0600。
    以前用 open(tmp, 'w') 按默认 umask 建临时文件再换过去，0600 的配置会变成 0644，同一台 Mac 的其他用户也能读（12-15）。"""
    mode = (os.stat(path).st_mode & 0o777) if os.path.exists(path) else 0o600
    tmp = path + '.tmp-xiufu'
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    with os.fdopen(fd, 'w', encoding='utf-8') as f:
        f.write(text)
    try: os.chmod(tmp, mode)      # 临时文件是上次中断留下的旧文件时，O_CREAT 的权限不生效
    except OSError: pass
    os.replace(tmp, path)


def _backup(p):
    if os.path.exists(p):
        b = f'{p}.bak-xiufu-{datetime.datetime.now():%Y%m%d-%H%M%S}'
        shutil.copy2(p, b)
        return b
    return None


def apply(target, entry=ENTRY):
    """target = claude / codex / gemini / cursor / claude_desktop / all。返回做了什么。"""
    if not os.path.exists(entry):
        raise RuntimeError(f'固定入口还没有：{entry}（打开一次视频修复工具就会生成）')
    if target == 'all':
        p = plan(entry)
        res = {}
        # 一键直连：已安装的客户端 + 三大主力（Claude Code / Codex / Gemini CLI）全部配好
        for name, key, _ in TARGETS:
            if key in ('claude', 'codex', 'gemini') or p.get(name, {}).get('已安装'):
                res.update(apply(key, entry))
        return res
    if target == 'claude':
        cli = claude_cli()
        if cli:
            subprocess.run([cli, 'mcp', 'remove', '--scope', 'user', 'xiufu'], capture_output=True)
            r = subprocess.run([cli, 'mcp', 'add', '--scope', 'user', 'xiufu', '-e', 'XIUFU_SOURCE=Claude', '--', entry, 'mcp'],
                               capture_output=True, text=True)
            if r.returncode == 0:
                return {'Claude Code': '已用 claude 命令加上（user 范围）'}
            # CLI 失败时自动回退直接写 ~/.claude.json，不卡住用户
        cj = _home('~/.claude.json')
        b = _write_json_server(cj, json_snippet(entry, 'Claude', with_type=True))
        return {'Claude Code': f'已写进 {cj}' + (f'（备份 {b}）' if b else '')}
    if target == 'codex':
        ct = _home('~/.codex/config.toml')
        os.makedirs(os.path.dirname(ct), exist_ok=True)
        txt = open(ct, encoding='utf-8').read() if os.path.exists(ct) else ''
        b = _backup(ct)
        blk = codex_block(entry)
        if '[mcp_servers.xiufu]' in txt:
            txt = re.sub(r'\[mcp_servers\.xiufu\]\n(?:(?!\[).*\n?)*', blk, txt)
        else:
            txt = txt + ('' if not txt or txt.endswith('\n') else '\n') + ('\n' if txt else '') + blk
        _write_text(ct, txt)
        return {'Codex': f'已写进 {ct}' + (f'（备份 {b}）' if b else '')}
    if target == 'gemini':
        gj = _home('~/.gemini/settings.json')
        b = _write_json_server(gj, json_snippet(entry, 'Gemini', with_type=False))
        return {'Gemini CLI': f'已写进 {gj}' + (f'（备份 {b}）' if b else '')}
    if target == 'cursor':
        cj = _home('~/.cursor/mcp.json')
        b = _write_json_server(cj, json_snippet(entry, 'Cursor', with_type=False))
        return {'Cursor': f'已写进 {cj}' + (f'（备份 {b}）' if b else '')}
    if target == 'claude_desktop':
        done = []
        for i, cdj in enumerate(claude_desktop_configs()):     # Windows 两份都写（不知道装的是哪种版本时最稳）
            if i and not plat.IS_WIN: break
            b = _write_json_server(cdj, json_snippet(entry, 'ClaudeDesktop', with_type=False))
            done.append(f'已写进 {cdj}' + (f'（备份 {b}）' if b else ''))
        return {'Claude Desktop': '；'.join(done)}
    raise ValueError(f'target 只能是 claude / codex / gemini / cursor / claude_desktop / all，不是 {target!r}')


def _remove_json_server(path):
    if not os.path.exists(path): return None
    try:
        d = json.loads(open(path, encoding='utf-8-sig').read() or '{}')
    except ValueError:
        return f'{path} 不是有效的 JSON，没动它'
    ms = d.get('mcpServers') if isinstance(d, dict) else None
    if not isinstance(ms, dict) or 'xiufu' not in ms: return None
    b = _backup(path)
    del ms['xiufu']
    _write_text(path, json.dumps(d, ensure_ascii=False, indent=2))
    return f'已从 {path} 去掉（备份 {b}）'


def remove():
    """卸载用：把各处的 xiufu 连接去掉（先备份；别的设置不动）。返回做了什么。"""
    out = {}
    cli = claude_cli()
    if cli:
        r = subprocess.run([cli, 'mcp', 'remove', '--scope', 'user', 'xiufu'], capture_output=True, text=True)
        if r.returncode == 0: out['Claude Code'] = '已用 claude mcp remove 去掉'
    for name, path in (('Claude Code', _home('~/.claude.json')), ('Gemini CLI', _home('~/.gemini/settings.json')),
                       ('Cursor', _home('~/.cursor/mcp.json')), *[('Claude Desktop', p) for p in claude_desktop_configs()]):
        r = _remove_json_server(path)
        if r: out[name] = (out[name] + '；' if name in out else '') + r
    ct = _home('~/.codex/config.toml')
    if os.path.exists(ct):
        txt = open(ct, encoding='utf-8').read()
        if '[mcp_servers.xiufu]' in txt:
            b = _backup(ct)
            txt = re.sub(r'\[mcp_servers\.xiufu\]\n(?:(?!\[).*\n?)*', '', txt)
            _write_text(ct, txt)
            out['Codex'] = f'已从 {ct} 去掉（备份 {b}）'
    return out


def main(argv):
    if '--remove' in argv:
        print(json.dumps(remove(), ensure_ascii=False))
        return
    show = '--show' in argv
    ts = [a for a in argv if not a.startswith('--')] or ['all']
    if show:
        print(json.dumps(plan(), ensure_ascii=False, indent=1))
        return
    out = {}
    for t in ts:
        out.update(apply(t))
    print(json.dumps(out, ensure_ascii=False))
