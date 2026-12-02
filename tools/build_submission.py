# -*- coding: utf-8 -*-
"""生成提交包。**版本号自动同步，不手写**。

## 为什么要有这个脚本

第 13 轮评审抓到 R4：提交包说明写源码是 `746f84f`，包里的 zip 却叫 `4ace6a0`。
原因是我每轮都用 git 哈希重命名 zip，却忘了改说明里的字面量。
这种瑕疵不致命，但会被质疑「材料一致性」——资格复核时最不该出。

现在的做法：
  1. 从 `git rev-parse` 取当前 commit，先改写 `提交包说明.md` 里的版本号；
  2. 用它导出源码包、命名；
  3. **打包后反查**：说明里写的哈希必须等于包内 zip 名，否则直接报错退出。

## 用法

    python tools/build_submission.py [--video <视频路径>] [--out <输出zip>]

视频与 04 用户证明不在仓库里（体积/隐私），从指定位置取；缺了会明确报错，不静默跳过。
"""
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile

sys.stdout.reconfigure(encoding="utf-8")

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MAT = os.path.join(ROOT, "参赛材料")
DEFAULT_VIDEO = "C:/Users/k1753/Desktop/03-VoucherTutor-演示视频-3min.mp4"
DESC = os.path.join(MAT, "提交包说明.md")

# 除源码包外的固定成员：(包内名, 来源)
MEMBERS = [
    ("01-必交-作品信息收集表-终版v3.docx", "作品信息收集表-终版v3.docx", True),
    ("02-必交-设计方案-终版-v2.pdf", "设计方案-终版.pdf", True),
    ("03-VoucherTutor-演示视频-3min.mp4", None, False),
    ("04-用户使用证明_两份合并.pdf", "用户使用证明-两家盖章.pdf", True),
    ("05-必交-材料汇编-终版.pdf", "材料汇编-终版.pdf", True),
    ("06-必交-证据链文档-附截图.pdf", "证据链文档-附截图.pdf", True),
    ("补充证据汇编.pdf", "补充证据汇编.pdf", True),
    ("README.md", "../README.md", True),
    ("提交包说明.md", "提交包说明.md", True),
    ("真实数据使用与脱敏说明.pdf", "真实数据使用与脱敏说明.pdf", True),
]


def git_hash():
    return subprocess.run(["git", "-C", ROOT, "rev-parse", "--short", "HEAD"],
                          capture_output=True, text=True, check=True).stdout.strip()


def sync_desc(h):
    """把说明里的版本号改成当前哈希。"""
    with open(DESC, encoding="utf-8") as f:
        s = f.read()
    orig = s
    s = re.sub(r"代码提交：`[0-9a-f]{7,}`", "代码提交：`%s`" % h, s)
    s = re.sub(r"\| VoucherTutor-源码-[0-9a-f]{7,}\.zip \| 与 `[0-9a-f]{7,}` 完全一致",
               "| VoucherTutor-源码-%s.zip | 与 `%s` 完全一致" % (h, h), s)
    if s != orig:
        with open(DESC, "w", encoding="utf-8") as f:
            f.write(s)
        print("提交包说明已同步为 %s" % h)
    return h


def subset_pdf(src, dst):
    import pymupdf as f
    d = f.open(src)
    d.subset_fonts()
    d.save(dst, garbage=4, deflate=True, clean=True)
    d.close()


def arg(flag, default=None):
    return sys.argv[sys.argv.index(flag) + 1] if flag in sys.argv else default


def main():
    h = sync_desc(git_hash())
    video = arg("--video", DEFAULT_VIDEO)
    out = arg("--out", os.path.join(os.path.dirname(DEFAULT_VIDEO),
                                    "初赛提交包-%s.zip" % h))
    if not os.path.exists(video):
        raise SystemExit("找不到视频：%s\n用 --video 指定" % video)

    stage = tempfile.mkdtemp()
    srczip = os.path.join(out, "..", "VoucherTutor-源码-%s.zip" % h)
    srczip = os.path.abspath(srczip)
    subprocess.run(["git", "-C", ROOT, "archive", "--format=zip",
                    "--prefix=VoucherTutor-Source-%s/" % h, "-o", srczip, "HEAD",
                    "--", "LICENSE", "README.md", "requirements.txt", "_t", "agents",
                    "core", "data", "docs", "llm", "static", "tests", "tools",
                    "app.py", "config.py", "erp_receiver.py"], check=True)

    items = []
    for arc, rel, is_repo in MEMBERS:
        if rel is None:
            items.append((arc, video))
            continue
        sp = os.path.normpath(os.path.join(MAT, rel))
        if not os.path.exists(sp):
            raise SystemExit("缺少成员：%s" % sp)
        dp = os.path.join(stage, arc)
        if arc.endswith(".pdf"):
            subset_pdf(sp, dp)
        else:
            shutil.copy2(sp, dp)
        items.append((arc, dp))
    items.insert(7, ("VoucherTutor-源码-%s.zip" % h, srczip))

    if os.path.exists(out):
        os.remove(out)
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for arc, sp in items:
            z.write(sp, arc)

    # ---- 打包后反查：说明里的哈希必须等于包内 zip 名 ----
    z = zipfile.ZipFile(out)
    assert z.testzip() is None, "包完整性校验失败"
    names = z.namelist()
    inner = [n for n in names if n.startswith("VoucherTutor-源码-")]
    desc = z.read("提交包说明.md").decode("utf-8")
    said = re.search(r"代码提交：`([0-9a-f]{7,})`", desc).group(1)
    if not inner or said not in inner[0]:
        raise SystemExit("❌ 版本号不一致：说明写 %s，包内为 %s" % (said, inner))
    print("✅ 版本号一致：%s（说明与包内 zip 名均为 %s）" % (said, inner[0]))

    v = z.read("03-VoucherTutor-演示视频-3min.mp4")
    print("包 %.1f MB / %d 个文件" % (os.path.getsize(out) / 1048576, len(names)))
    print("视频 md5 %s · %.2f MB" % (hashlib.md5(v).hexdigest(), len(v) / 1048576))
    print("输出：%s" % out)
    os.remove(srczip)
    shutil.rmtree(stage)


if __name__ == "__main__":
    main()
