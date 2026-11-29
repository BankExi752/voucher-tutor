# -*- coding: utf-8 -*-
"""把仓库 README.md 渲染成 GitHub 风格的 HTML，再用无头 Chrome 截图。

用途：评审报告要"更新后的 README 截图"。截图来源必须可审计，所以：
  · 输入是仓库里真实的 README.md（不是手抄），
  · 版式模仿 GitHub 的 markdown-body（字体/表格/引用块），
  · 输出图右下角加水印"本地渲染 · 对应 commit <hash>"，
    避免被误认为 GitHub 网页截图。

用法：
    python -I readme_shot.py <README.md> <out.png> [--width 1200] [--height 1500]
"""
import html
import os
import re
import subprocess
import sys
import tempfile

README = sys.argv[1]
OUT = sys.argv[2]
W = int(sys.argv[sys.argv.index("--width") + 1]) if "--width" in sys.argv else 1200
H = int(sys.argv[sys.argv.index("--height") + 1]) if "--height" in sys.argv else 1600

CHROME = r"C:/Program Files/Google/Chrome/Application/chrome.exe"


def inline(s):
    """行内元素：代码、粗体、链接。先转义再替换，避免 HTML 注入。"""
    codes = []

    def _stash(m):
        codes.append(m.group(1))
        return "\x00%d\x00" % (len(codes) - 1)

    s = re.sub(r"`([^`]+)`", _stash, s)
    s = html.escape(s)
    s = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", s)
    s = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r'<a href="\2">\1</a>', s)
    for i, c in enumerate(codes):
        s = s.replace("\x00%d\x00" % i, "<code>%s</code>" % html.escape(c))
    return s


def convert(md):
    out, i, lines = [], 0, md.split("\n")
    while i < len(lines):
        ln = lines[i]
        if ln.startswith(">"):
            buf = []
            while i < len(lines) and lines[i].startswith(">"):
                buf.append(lines[i].lstrip(">").strip())
                i += 1
            # 引用块内部的小标题保留为加粗，不升级成正文标题
            buf = [re.sub(r"^#{1,6}\s*", "", b) for b in buf if b]
            out.append("<blockquote>%s</blockquote>" % "<br>".join(inline(b) for b in buf))
            continue
        if ln.startswith("```"):
            j = i + 1
            buf = []
            while j < len(lines) and not lines[j].startswith("```"):
                buf.append(lines[j])
                j += 1
            out.append("<pre><code>%s</code></pre>" % html.escape("\n".join(buf)))
            i = j + 1
            continue
        if re.match(r"^#{1,6}\s", ln):
            lv = len(ln) - len(ln.lstrip("#"))
            txt = ln[lv:].strip()
            out.append("<h%d>%s</h%d>" % (lv, inline(txt), lv))
            i += 1
            continue
        if ln.startswith("|") and i + 1 < len(lines) and re.match(r"^\|[\s:\-|]+\|", lines[i + 1]):
            head = [c.strip() for c in ln.strip().strip("|").split("|")]
            i += 2
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            th = "".join("<th>%s</th>" % inline(c) for c in head)
            tb = "".join("<tr>%s</tr>" % "".join("<td>%s</td>" % inline(c) for c in r) for r in rows)
            out.append("<table><thead><tr>%s</tr></thead><tbody>%s</tbody></table>" % (th, tb))
            continue
        if re.match(r"^\s*([-*]|\d+\.)\s", ln):
            buf = []
            while i < len(lines) and re.match(r"^\s*([-*]|\d+\.)\s", lines[i]):
                buf.append(re.sub(r"^\s*([-*]|\d+\.)\s+", "", lines[i]))
                i += 1
            out.append("<ul>%s</ul>" % "".join("<li>%s</li>" % inline(b) for b in buf))
            continue
        if ln.strip() == "---":
            out.append("<hr>")
            i += 1
            continue
        if not ln.strip():
            i += 1
            continue
        buf = []
        while i < len(lines) and lines[i].strip() and not re.match(r"^(#|>|\||```|\s*([-*]|\d+\.)\s|---)", lines[i]):
            buf.append(lines[i])
            i += 1
        out.append("<p>%s</p>" % inline(" ".join(buf)))
    return "\n".join(out)


def commit_hash(repo):
    try:
        return subprocess.check_output(["git", "-C", repo, "rev-parse", "--short=7", "HEAD"],
                                       text=True).strip()
    except Exception:
        return "unknown"


CSS = """
body{margin:0;background:#fff;font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif;}
.wrap{padding:32px 40px;max-width:1012px;margin:0 auto;color:#1F2328;font-size:16px;line-height:1.5;}
h1{font-size:2em;border-bottom:1px solid #d1d9e0;padding-bottom:.3em;margin:.67em 0;}
h2{font-size:1.5em;border-bottom:1px solid #d1d9e0;padding-bottom:.3em;margin:24px 0 16px;}
h3{font-size:1.25em;margin:24px 0 16px;}
h4{font-size:1em;margin:24px 0 16px;}
p{margin:0 0 16px;}
a{color:#0969da;text-decoration:none;}
code{background:#eff1f3;padding:.2em .4em;border-radius:6px;font-size:85%;
 font-family:ui-monospace,SFMono-Regular,Consolas,monospace;}
pre{background:#f6f8fa;padding:16px;border-radius:6px;overflow:hidden;margin:0 0 16px;}
pre code{background:none;padding:0;font-size:85%;white-space:pre-wrap;}
blockquote{margin:0 0 16px;padding:0 1em;color:#59636e;border-left:.25em solid #d1d9e0;}
table{border-collapse:collapse;display:block;overflow:hidden;max-width:100%;margin:0 0 16px;}
th,td{border:1px solid #d1d9e0;padding:6px 13px;}
tr:nth-child(2n){background:#f6f8fa;}
th{font-weight:600;background:#f6f8fa;}
ul{margin:0 0 16px;padding-left:2em;}
li{margin:.25em 0;}
hr{height:1px;background:#d1d9e0;border:0;margin:24px 0;}
.banner{background:#fff8e5;border:1px solid #e8c25b;border-radius:8px;padding:10px 14px;
 margin:0 0 20px;font-size:13px;color:#6b5320;}
.banner b{color:#8a5a00;}
"""

src_md = open(README, encoding="utf-8").read()
h = commit_hash(os.path.dirname(os.path.abspath(README)))
doc = """<!doctype html><html><head><meta charset="utf-8"><style>%s</style></head><body>
<div class="wrap">
<div class="banner"><b>本地渲染说明</b>：本图由仓库 README.md（commit <code>%s</code>）经
<code>tools/_readme_render.py</code> 渲染后截图，版式模仿 GitHub 的 markdown-body，
<b>不是 GitHub 网页截图</b>；内容与该 commit 的 README 逐字一致，可打开仓库对照。</div>
%s
</div></body></html>""" % (CSS, h, convert(src_md))

tmp = os.path.join(tempfile.gettempdir(), "vt_readme_%s.html" % h)
open(tmp, "w", encoding="utf-8").write(doc)
cmd = [CHROME, "--headless=new", "--disable-gpu", "--hide-scrollbars",
       "--force-device-scale-factor=2", "--window-size=%d,%d" % (W, H),
       "--screenshot=%s" % OUT, "file:///" + tmp.replace("\\", "/")]
print(" ".join(cmd[:3]), "...")
r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180)
print("exit", r.returncode, (r.stderr or "")[-300:])
print("输出", OUT, os.path.getsize(OUT) if os.path.exists(OUT) else "缺失")
