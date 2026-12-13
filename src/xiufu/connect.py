"""连接 Claude Code / Codex（分发版，团队成员各自电脑）：让它们的智能体能通过 MCP 操作视频修复工具。

- 固定入口 ~/Library/Application Support/视频修复工具/bin/xiufu：Mac 程序每次启动都写一遍（指向程序包里的引擎），
  程序挪了位置、升级了也不用重新连
- Claude Code：有 claude 命令就 `claude mcp add --scope user xiufu -e XIUFU_SOURCE=Claude -- 入口 mcp`；
  没有就改 ~/.claude.json 的 mcpServers.xiufu（先备份成 .claude.json.bak-xiufu-时间）
- Codex：改 ~/.codex/config.toml 的 [mcp_servers.xiufu] 一节（先备份；有这一节就换掉，没有就加在末尾）
- 先 plan() 给人看要写什么、写到哪，点了确认才 apply()
用法：xiufu connect [--show] [claude|codex|all]
"""
import datetime, json, os, re, shutil, subprocess

ENTRY = os.path.expanduser('~/Library/Application Support/视频修复工具/bin/xiufu')


def _home(p): return os.path.expanduser(p)


def claude_cli():
    for p in (shutil.which('claude'), _home('~/.claude/local/claude'), '/opt/homebrew/bin/claude', '/usr/local/bin/claude'):
        if p and os.path.exists(p): return p
    return None


def codex_block(entry=ENTRY):
    return f'[mcp_servers.xiufu]\ncommand = {json.dumps(entry, ensure_ascii=False)}\nargs = ["mcp"]\nenv = {{ XIUFU_SOURCE = "Codex" }}\n'


def plan(entry=ENTRY):
    """要做的事（给人看）。"""
    out = {'入口': {'文件': entry, '在': os.path.exists(entry)}}
    cli = claude_cli()
    cj = _home('~/.claude.json')
    cur = None
    try: cur = json.load(open(cj, encoding='utf-8')).get('mcpServers', {}).get('xiufu')
    except (OSError, ValueError): pass
    want = {'type': 'stdio', 'command': entry, 'args': ['mcp'], 'env': {'XIUFU_SOURCE': 'Claude'}}
    out['Claude Code'] = {'已连好': bool(cur and cur.get('command') == entry),
                          '做法': f'运行：{cli} mcp add --scope user xiufu -e XIUFU_SOURCE=Claude -- "{entry}" mcp' if cli
                          else f'改 {cj}：mcpServers.xiufu = {json.dumps(want, ensure_ascii=False)}（先备份）'}
    ct = _home('~/.codex/config.toml')
    txt = open(ct, encoding='utf-8').read() if os.path.exists(ct) else ''
    out['Codex'] = {'已连好': codex_block(entry).strip() in txt,
                    '做法': f'{"改" if txt else "新建"} {ct}：{"换掉" if "[mcp_servers.xiufu]" in txt else "末尾加上"}\n{codex_block(entry)}（先备份）'}
    return out


def _backup(p):
    if os.path.exists(p):
        b = f'{p}.bak-xiufu-{datetime.datetime.now():%Y%m%d-%H%M%S}'
        shutil.copy2(p, b); return b


def apply(target, entry=ENTRY):
    """target = claude / codex。返回做了什么。"""
    if not os.path.exists(entry): raise RuntimeError(f'固定入口还没有：{entry}（打开一次视频修复工具就会生成）')
    if target == 'claude':
        cli = claude_cli()
        if cli:
            subprocess.run([cli, 'mcp', 'remove', '--scope', 'user', 'xiufu'], capture_output=True)
            r = subprocess.run([cli, 'mcp', 'add', '--scope', 'user', 'xiufu', '-e', 'XIUFU_SOURCE=Claude', '--', entry, 'mcp'],
                               capture_output=True, text=True)
            if r.returncode: raise RuntimeError(f'claude mcp add 失败：{(r.stderr or r.stdout).strip()[:300]}')
            return {'Claude Code': '已用 claude 命令加上（user 范围）'}
        cj = _home('~/.claude.json')
        d = json.load(open(cj, encoding='utf-8')) if os.path.exists(cj) else {}
        b = _backup(cj)
        d.setdefault('mcpServers', {})['xiufu'] = {'type': 'stdio', 'command': entry, 'args': ['mcp'], 'env': {'XIUFU_SOURCE': 'Claude'}}
        tmp = cj + '.tmp-xiufu'
        with open(tmp, 'w', encoding='utf-8') as f: json.dump(d, f, ensure_ascii=False, indent=2)
        os.replace(tmp, cj)
        return {'Claude Code': f'已写进 {cj}' + (f'（备份 {b}）' if b else '')}
    if target == 'codex':
        ct = _home('~/.codex/config.toml')
        os.makedirs(os.path.dirname(ct), exist_ok=True)
        txt = open(ct, encoding='utf-8').read() if os.path.exists(ct) else ''
        b = _backup(ct)
        blk = codex_block(entry)
        if '[mcp_servers.xiufu]' in txt:      # 换掉这一节（到下一个 [ 开头的行为止）
            txt = re.sub(r'\[mcp_servers\.xiufu\]\n(?:(?!\[).*\n?)*', blk, txt)
        else:
            txt = txt + ('' if not txt or txt.endswith('\n') else '\n') + ('\n' if txt else '') + blk
        with open(ct + '.tmp-xiufu', 'w', encoding='utf-8') as f: f.write(txt)
        os.replace(ct + '.tmp-xiufu', ct)
        return {'Codex': f'已写进 {ct}' + (f'（备份 {b}）' if b else '')}
    raise ValueError('target 只能是 claude / codex')


def main(argv):
    show = '--show' in argv
    ts = [a for a in argv if not a.startswith('--')] or ['all']
    ts = ['claude', 'codex'] if ts == ['all'] else ts
    if show:
        print(json.dumps(plan(), ensure_ascii=False, indent=1)); return
    for t in ts: print(json.dumps(apply(t), ensure_ascii=False))
