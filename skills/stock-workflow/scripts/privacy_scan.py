#!/usr/bin/env python3
"""发布前隐私检查：扫描目录里是否混入个人账户信息。

检查项（标记来自你自己的 profile.json，所以本脚本本身不含任何个人数据）：
- profile 里的 A 仓代码（含 6 位裸代码）、标签、执行清单/状态文件名、privacy_markers 自定义词
- 用户主目录的绝对路径（如 /Users/<你>/、/home/<你>/）
没有 profile 时只查绝对路径。

用法：python3 privacy_scan.py <目录> [<目录> ...]
退出码：0 干净；1 发现可疑内容；3 profile 解析失败（无法确认是否干净）。
"""
from __future__ import annotations

import os
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import profile as prof  # noqa: E402

SKIP_DIRS = {".git", "__pycache__", "node_modules", ".venv"}
TEXT_SUFFIX = {".md", ".py", ".json", ".sh", ".txt", ".yaml", ".yml", ".toml", ".js", ".ts", ""}


def markers() -> tuple[list[str], str]:
    state, d, info = prof.load()
    if state == "error":
        print(f"profile 解析失败，无法确认是否干净：{info}")
        sys.exit(3)
    home = str(Path.home())
    ms = [home + "/"]
    if d:
        for code in d.get("a_positions", {}):
            ms += [code, code.split(".")[0]]
        if d.get("label"):
            ms.append(d["label"])
        for k in ("checklist", "state_file"):
            if d.get(k):
                ms.append(Path(os.path.expanduser(d[k])).name)
        ms += [m for m in d.get("privacy_markers", []) if m]
    return sorted(set(ms), key=len, reverse=True), state


def scan(root: Path, ms: list[str]) -> list[str]:
    hits = []
    pat = re.compile("|".join(re.escape(m) for m in ms))
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [x for x in dirnames if x not in SKIP_DIRS]
        for fn in filenames:
            f = Path(dirpath) / fn
            if f.suffix not in TEXT_SUFFIX or fn == "privacy_scan.py":
                continue
            try:
                for i, line in enumerate(f.read_text(encoding="utf-8").splitlines(), 1):
                    m = pat.search(line)
                    if m:
                        hits.append(f"{f.relative_to(root)}:{i}: 命中「{m.group(0)}」 {line.strip()[:100]}")
            except (UnicodeDecodeError, OSError):
                continue
    return hits


def main() -> int:
    if len(sys.argv) < 2:
        print(__doc__)
        return 2
    ms, state = markers()
    print(f"检查标记 {len(ms)} 个（{'含个人外挂标记' if state == 'ok' else '无个人外挂，只查绝对路径'}）")
    bad = 0
    for root in sys.argv[1:]:
        hits = scan(Path(os.path.expanduser(root)), ms)
        bad += len(hits)
        print(f"\n{root}：{'干净' if not hits else f'发现 {len(hits)} 处'}")
        for h in hits[:50]:
            print("  " + h)
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
