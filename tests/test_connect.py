"""连接 Claude Code / Codex：在临时 HOME 里试写（不碰真设置）——先备份、写对位置、重复连只换不加、原有设置不丢。"""
import json, os

import pytest

from xiufu import connect


@pytest.fixture
def home(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))                 # Windows 上 ~ 是 USERPROFILE，不看 HOME
    monkeypatch.setenv('APPDATA', str(tmp_path / 'AppData' / 'Roaming')); monkeypatch.setenv('LOCALAPPDATA', str(tmp_path / 'AppData' / 'Local'))
    monkeypatch.setattr(connect, 'claude_cli', lambda: None)
    entry = tmp_path / 'Library' / 'xiufu'; entry.parent.mkdir(parents=True); entry.write_text('#!/bin/sh\n')
    return tmp_path, str(entry)


def test_claude_json(home):
    h, entry = home
    (h / '.claude.json').write_text(json.dumps({'mcpServers': {'别的': {'command': 'x'}}, 'theme': 'dark'}))
    p = connect.plan(entry)
    assert not p['Claude Code']['已连好'] and '.claude.json' in p['Claude Code']['做法']
    connect.apply('claude', entry)
    d = json.loads((h / '.claude.json').read_text())
    assert d['mcpServers']['xiufu']['command'] == entry and d['mcpServers']['别的'] and d['theme'] == 'dark'
    assert any(f.name.startswith('.claude.json.bak-xiufu-') for f in h.iterdir())
    assert connect.plan(entry)['Claude Code']['已连好']


def test_codex_toml(home):
    h, entry = home
    (h / '.codex').mkdir(); ct = h / '.codex' / 'config.toml'
    ct.write_text('model = "x"\n\n[mcp_servers.xiufu]\ncommand = "/旧/路径"\nargs = ["mcp"]\n\n[plugins."a"]\nenabled = true\n')
    connect.apply('codex', entry)
    t = ct.read_text()
    assert t.count('[mcp_servers.xiufu]') == 1 and json.dumps(entry, ensure_ascii=False) in t and '/旧/路径' not in t
    assert 'model = "x"' in t and '[plugins."a"]' in t and 'enabled = true' in t
    connect.apply('codex', entry)
    assert ct.read_text().count('[mcp_servers.xiufu]') == 1 and connect.plan(entry)['Codex']['已连好']


def test_codex_new(home):
    h, entry = home
    connect.apply('codex', entry)
    assert '[mcp_servers.xiufu]' in (h / '.codex' / 'config.toml').read_text()


def test_gemini_cursor_and_all(home):
    h, entry = home
    (h / '.cursor').mkdir()
    p0 = connect.plan(entry)
    assert not p0['Gemini CLI']['已连好'] and '手动步骤' in p0['Gemini CLI']
    assert p0['Cursor']['已安装'] and not p0['Cursor']['已连好']
    res = connect.apply('all', entry)
    assert 'Claude Code' in res and 'Codex' in res and 'Gemini CLI' in res and 'Cursor' in res
    gj = json.loads((h / '.gemini' / 'settings.json').read_text())
    cj = json.loads((h / '.cursor' / 'mcp.json').read_text())
    assert gj['mcpServers']['xiufu']['command'] == entry and gj['mcpServers']['xiufu']['env']['XIUFU_SOURCE'] == 'Gemini'
    assert cj['mcpServers']['xiufu']['command'] == entry and cj['mcpServers']['xiufu']['env']['XIUFU_SOURCE'] == 'Cursor'
    p1 = connect.plan(entry)
    assert set(p1['摘要']['已连简称']) >= {'Claude', 'Codex', 'Gemini', 'Cursor'}
