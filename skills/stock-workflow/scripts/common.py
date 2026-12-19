"""stock-workflow 公共小工具：hithink-finance 调用（含 429 退避）、代码规范化、涨跌停幅度表、数据目录。

只用标准库。各脚本逐步迁移到这里（第 2 步），不要在这里堆业务逻辑。
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any

DATA_DIR = Path(os.environ.get("STOCK_WORKFLOW_DATA", Path.home() / ".agents" / "stock-workflow-data"))

# 非交互环境（launchd/cron）里 PATH 很短，补上常见的 node 全局目录
_EXTRA_BIN = [
    str(Path.home() / ".local/share/fnm/aliases/default/bin"),
    "/opt/homebrew/bin",
    "/usr/local/bin",
]


ST_RULE_CHANGE = "2026-07-06"   # 主板 ST 涨跌幅 5% → 10%


class HFError(RuntimeError):
    def __init__(self, msg: str, code: str = "", retryable: bool = False):
        super().__init__(msg)
        self.code = code
        self.retryable = retryable


def _hf_bin(env: dict) -> str:
    found = shutil.which("hithink-finance", path=env.get("PATH", ""))
    if found:
        return found
    raise HFError("找不到 hithink-finance（同花顺金融数据 CLI），请先安装并登录", code="NO_CLI")


def hf(*args: str, retries: int = 3, timeout: int = 90, pace: float = 0.0) -> Any:
    """调用 hithink-finance 并返回 data 字段。

    429 / 限流 / 上游临时错误按 2,4,8… 秒指数退避；重试时关闭常驻 worker（偶发断连）；
    参数错误等不可重试错误直接抛 HFError（RuntimeError 子类）。
    pace：每次调用前固定等待秒数，用于批量补采降速。
    """
    env = os.environ.copy()
    env["PATH"] = ":".join([env.get("PATH", "")] + [p for p in _EXTRA_BIN if p not in env.get("PATH", "")])
    binp = _hf_bin(env)
    last = None
    for attempt in range(retries):
        if pace:
            time.sleep(pace)
        label = " ".join(args[:3])
        if attempt >= 1:
            env["HITHINK_FINANCE_NO_WORKER"] = "1"
        try:
            p = subprocess.run([binp, *args, "--format", "json"], capture_output=True, text=True,
                               timeout=timeout, env=env)
            stderr = p.stderr
            raw = p.stdout.strip() or stderr.strip()          # 出错时 CLI 把错误 JSON 写在 stderr
            d = json.loads(raw) if raw.startswith("{") else {}
        except (subprocess.TimeoutExpired, json.JSONDecodeError) as e:
            d, stderr = {}, type(e).__name__
        if d.get("ok"):
            return d["data"]
        err = d.get("error") or {}
        if err:
            code = str(err.get("code", ""))
            msg = str(err.get("message", ""))
            retryable = bool(err.get("retryable")) or "429" in code or "429" in msg or "rate" in msg.lower() \
                or err.get("category") in ("rate_limit", "network", "server", "upstream")
            last = HFError(f"{label}: {code} {msg}", code=code, retryable=retryable)
        else:
            last = HFError(f"{label}: 无有效响应 {stderr[:200]}", retryable=True)
        if not last.retryable:
            raise last
        time.sleep(2 ** (attempt + 1))
    raise last


def thscode(code: str) -> str:
    """6 位代码 → 同花顺 thscode（600519 → 600519.SH）。"""
    code = code.strip().upper()
    if "." in code:
        return code
    if code.startswith("92"):
        return f"{code}.BJ"
    if code.startswith("900"):
        raise ValueError("B 股不适用")
    if code[0] in "695":
        return f"{code}.SH"
    if code[0] in "031":
        return f"{code}.SZ"
    if code[0] in "48":
        return f"{code}.BJ"
    raise ValueError(f"无法识别的代码：{code}")


def limit_pct(code: str, trade_date: str = "9999-12-31", is_st: bool = False) -> float:
    """涨跌停幅度（%）。不含新股上市前 5 个交易日不设涨跌幅的情况，调用方自行处理。

    主板 10%；主板 ST 在 2026-07-06 前为 5%、之后为 10%（沪深新版交易规则）；
    创业板 2020-08-24 起 20%（之前 10%，ST 5%）；科创板 20%；北交所 30%。
    """
    tc = thscode(code)
    if tc.endswith(".BJ"):
        return 30.0
    if tc.startswith("688") or tc.startswith("689"):
        return 20.0
    if tc.startswith("30"):
        if trade_date >= "2020-08-24":
            return 20.0
        return 5.0 if is_st else 10.0
    return 5.0 if (is_st and trade_date < ST_RULE_CHANGE) else 10.0


def write_json_atomic(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
