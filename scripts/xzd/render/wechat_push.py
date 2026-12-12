"""微信 iLink (wechat-clawbot-push) 真实图片推送适配器。"""
from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional


def find_wechat_python() -> Optional[str]:
    """查找安装了 wechat_clawbot_push 的 Python 解释器。"""
    env_py = os.environ.get("XZD_WECHAT_PYTHON")
    if env_py and Path(env_py).exists():
        return str(Path(env_py))

    if importlib.util.find_spec("wechat_clawbot_push") is not None:
        return sys.executable

    candidates = [
        Path.home() / ".workbuddy" / "binaries" / "python" / "envs" / "default" / "Scripts" / "python.exe",
        Path.home() / ".workbuddy" / "binaries" / "python" / "envs" / "default" / "python.exe",
        Path.home() / ".workbuddy" / "binaries" / "python" / "envs" / "default" / "bin" / "python",
    ]
    for c in candidates:
        if c.exists():
            return str(c)
    return None


def build_default_caption(signal: Dict[str, Any], decision: Dict[str, Any]) -> str:
    d_short = str(signal.get("date") or "")[5:].replace("-", "/")
    si = signal.get("si")
    state = signal.get("state")
    cap = decision.get("position_cap")
    reg = (signal.get("regime") or decision.get("regime") or {}).get("label") or ""
    emo = signal.get("emotion_e")
    eb = signal.get("emotion_band") or ""
    alloc = decision.get("allocation") or {}
    aw = alloc.get("weights") or {}
    ov = decision.get("overnight") or {}
    erp = decision.get("erp") or {}
    radar = decision.get("sector_radar") or {}
    hz = decision.get("horizon_advice") or {}
    verdict_plain = (
        str(decision.get("verdict") or "")
        .replace("<b>", "")
        .replace("</b>", "")
        .strip()
    )
    head = f"📊 小纵队体感 v3.2（{d_short} 收盘）｜SI {si}({state})"
    if reg and emo is not None:
        head += f"｜体制:{reg} · 纯情绪E={emo}({eb})"
    head += f"｜权益上限 {cap}%"
    lines = [head]
    if ov.get("light") or erp.get("erp_pct") is not None:
        meta_p = []
        if ov.get("light"):
            meta_p.append(f"{ov['light']}")
        if erp.get("erp_pct") is not None:
            meta_p.append(f"ERP估值 {erp['erp_pct']:.2f}%(5年{erp['rank_5y']:.0f}%分位)")
        lines.append("🌍 " + " ｜ ".join(meta_p))
    if aw:
        lines.append(
            f"🧭 短线四维：权益{alloc.get('equity_total')}%（红利{aw.get('div_low')}%/宽基{aw.get('broad_core')}%/成长{aw.get('growth_cap')}%）"
            f"+ 防御{alloc.get('defensive_total')}%（国债{aw.get('bond_10y')}%/黄金{aw.get('gold_etf')}%/现金{aw.get('cash')}%）"
        )
    if hz and hz.get("horizons"):
        h_segs = []
        for h in hz["horizons"]:
            lbl = h["key"].upper()
            extra = f"·{h['dca_pace']}" if h.get("dca_pace") else f"·{h['stance']}"
            h_segs.append(f"{lbl} {h['equity_range']}({extra.lstrip('·')})")
        lines.append("⏳ 中长期持仓：" + " ｜ ".join(h_segs))
    if radar and not radar.get("unavailable"):
        ls_n = "、".join(x["name"] for x in (radar.get("low_start") or [])[:3]) or "暂无"
        st_n = "、".join(x["name"] for x in (radar.get("strong_leaders") or [])[:3]) or "暂无"
        av_n = "、".join(x["name"] for x in (radar.get("avoid") or [])[:3]) or "暂无"
        lines.append(f"🔥 板块导航：低位盯[{ls_n}] ｜ 主线强[{st_n}] ｜ 高危躲[{av_n}]")
    lines.append(verdict_plain)
    return "\n".join(lines)


def refresh_wechat_token() -> Dict[str, Any]:
    """调用 wechat_clawbot_push --refresh 长轮询（约35秒）刷新 context_token（期间需手机向微信 bot 发任意一条消息）。"""
    py_bin = find_wechat_python()
    if not py_bin:
        return {"ok": False, "code": "NO_RUNTIME", "detail": "未找到安装了 wechat_clawbot_push 的 Python 环境"}
    cmd = [py_bin, "-m", "wechat_clawbot_push", "--refresh"]
    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)
    out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    ok = proc.returncode == 0 and "已获取并缓存" in out
    return {"ok": ok, "code": "OK" if ok else "REFRESH_FAIL", "python": py_bin, "detail": out}


def push_card_image(png_path: Path, caption: Optional[str] = None) -> Dict[str, Any]:
    png_path = Path(png_path).resolve()
    if not png_path.exists():
        raise FileNotFoundError(f"待推送图片不存在: {png_path}")

    py_bin = find_wechat_python()
    if not py_bin:
        return {
            "ok": False,
            "code": "NO_RUNTIME",
            "detail": "未找到安装了 wechat_clawbot_push 的 Python 环境（可通过 XZD_WECHAT_PYTHON 指定）",
        }

    cmd = [py_bin, "-m", "wechat_clawbot_push.send_image", "--image", str(png_path)]
    if caption:
        cmd.extend(["--caption", caption])

    proc = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=90)
    out = ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()
    ok = proc.returncode == 0 and "[OK]" in out
    code = "OK" if ok else ("TOKEN_EXPIRED" if "TOKEN_EXPIRED" in out or "ret -2" in out else "PUSH_FAIL")
    return {
        "ok": ok,
        "code": code,
        "python": py_bin,
        "detail": out,
    }
