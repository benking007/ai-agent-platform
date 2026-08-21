"""AI 分析师侧栏 markdown 渲染：脚本加载顺序 + 挤格式预处理。"""

from __future__ import annotations

import subprocess
from pathlib import Path

DASHBOARD_DIR = Path(__file__).resolve().parents[1]
STATIC = DASHBOARD_DIR / "static"


def test_index_loads_marked_before_md_render_before_sidebar():
    html = (STATIC / "index.html").read_text(encoding="utf-8")
    marked = html.index("/static/vendor/marked.min.js")
    md_render = html.index("/static/md_render.js")
    sidebar = html.index("/static/agent-sidebar.js")
    assert marked < md_render < sidebar
    assert (STATIC / "vendor" / "marked.min.js").is_file()
    assert (STATIC / "md_render.js").is_file()


def test_sidebar_uses_render_md_for_assistant():
    js = (STATIC / "agent-sidebar.js").read_text(encoding="utf-8")
    assert "function renderMd(" in js
    assert "window.renderMarkdown" in js
    assert "looksLikeRawPipeTable" in js
    css = (STATIC / "agent-sidebar.css").read_text(encoding="utf-8")
    assert "white-space: pre-wrap" not in css.split(".agent-msg-body")[1].split(".agent-tool")[0]


def test_normalize_and_marked_render_compact_chinese_markdown():
    script = r"""
const fs = require('fs');
const vm = require('vm');
const staticDir = process.argv[process.argv.length - 1];
const ctx = { console };
ctx.window = ctx;
ctx.globalThis = ctx;
ctx.self = ctx;
vm.createContext(ctx);
vm.runInContext(fs.readFileSync(staticDir + '/common.js', 'utf8'), ctx);
vm.runInContext(fs.readFileSync(staticDir + '/vendor/marked.min.js', 'utf8'), ctx);
vm.runInContext(fs.readFileSync(staticDir + '/md_render.js', 'utf8'), ctx);
if (typeof ctx.renderMarkdown !== 'function') throw new Error('renderMarkdown missing');
if (typeof ctx.normalizeChatMarkdown !== 'function') throw new Error('normalize missing');

const well = '## 正常标题\n\n**正常粗体**\n\n- 正常列表\n\n| A | B |\n| --- | --- |\n| 1 | 2 |';
if (ctx.normalizeChatMarkdown(well) !== well) throw new Error('well-formed mutated');

const compact = [
  '##结论**融资融券余额 =总量。**它是指标。',
  '###一、拆开看两个余额|指标 |含义 |\n|---|---|\n| a | b |',
  '###二、怎么读1. **融资余额**',
  '###三、提醒-两融余额是**日终数据**',
  '异常。##结论**这不是异常**',
].join('\n\n');
const html = ctx.renderMarkdown(compact);
if (!html.includes('<h2>') || !html.includes('<h3>')) throw new Error('headings not rendered: ' + html);
if (!html.includes('<table')) throw new Error('table not rendered: ' + html);
if (!html.includes('<strong>')) throw new Error('bold not rendered: ' + html);
if (!html.includes('<ul') && !html.includes('<ol')) throw new Error('list not rendered: ' + html);
if (html.includes('##结论') || html.includes('###一')) throw new Error('raw heading left: ' + html);
if (/\|---\|/.test(html)) throw new Error('raw table sep left: ' + html);
console.log('ok');
"""
    proc = subprocess.run(
        ["node", "-e", script, str(STATIC)],
        check=False,
        capture_output=True,
        text=True,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    assert "ok" in proc.stdout
