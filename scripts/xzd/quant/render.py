"""三船量化选股卡 HTML/PNG 渲染与微信推送（复用 xzd.render.screenshot 与 wechat_push）。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

from xzd import config, store
from xzd.render import screenshot, wechat_push


def render_pick_html(pick_data: Dict[str, Any], out_html: Path) -> Path:
    tpl = config.TEMPLATES_DIR / "quant_pick_card.html"
    html = tpl.read_text(encoding="utf-8")
    anchor = "/*__DATA__*/{}"
    if anchor not in html:
        raise ValueError(f"选股卡模板缺少数据锚点 {anchor}: {tpl}")
    injected = html.replace(anchor, "/*__DATA__*/" + json.dumps(pick_data, ensure_ascii=False))
    out_html.parent.mkdir(parents=True, exist_ok=True)
    out_html.write_text(injected, encoding="utf-8")
    return out_html


def build_pick_caption(data: Dict[str, Any]) -> str:
    m = data.get("market") or {}
    d = str(data.get("date") or "")[5:].replace("-", "/")
    tag = "14:50尾盘版" if data.get("mode") == "intraday" else "早8点收盘版"
    lines = [
        f"🚢 小纵队三船量化选股 v4.1（{d} {tag}）｜全A温度 {m.get('temperature')}°({m.get('zone')}·{m.get('trend')})｜权益上限 {m.get('zone_cap')}%",
    ]
    led = data.get("ledger") or {}
    if led.get("circuit_breaker_label"):
        lines.append(
            f"🛡️ {led['circuit_breaker_label']}｜近{led.get('window_days',20)}日模拟胜率{led.get('win_rate',0)}%·累计{led.get('cum_ret_pct',0):+.1f}%·回撤{led.get('cur_dd_pct',0):.1f}%"
        )
    boats = data.get("boats") or {}
    b_stat = [f"{boats[k]['boat']}:{'开船' if boats[k].get('active') else '休整'}" for k in ("short", "swing", "mid") if k in boats]
    lines.append("⛵ 三船状态：" + " ｜ ".join(b_stat))
    feat = data.get("featured") or []
    if feat:
        lines.append("🎯 今日精选（单票≤" + str(m.get("per_stock_pct", 15)) + "%）：")
        for x in feat[:5]:
            sl = (x.get("exit_plan") or {}).get("stop_loss_px")
            sl_s = f" 止损{sl}" if sl else ""
            lines.append(
                f"  • {x['name']}({x['code']}) [{x['boat']}·{x['signal_name']}] ¥{x['price']}({x['pct1']:+.1f}%) {x['industry']}{sl_s}"
            )
    else:
        lines.append(f"🎯 当前「{m.get('zone')}」温区无达标精选标的，宁缺毋滥，空仓观望或盯观察池。")
    sec = data.get("sectors") or {}
    st = "、".join(x["name"] for x in (sec.get("strong") or [])[:4]) or "暂无"
    ls = "、".join(x["name"] for x in (sec.get("low_start") or [])[:4]) or "暂无"
    lines.append(f"🔥 行业轮动：主线[{st}] ｜ 低位启动[{ls}]")
    return "\n".join(lines)


def render_and_push_pick_card(
    pick_data: Dict[str, Any],
    strict: bool = True,
    push_wechat: bool = False,
    skip_if_pushed: bool = False,
) -> Dict[str, Any]:
    out_dir = config.get_output_dir() / "quant"
    out_dir.mkdir(parents=True, exist_ok=True)
    d = pick_data["date"]
    mode = pick_data.get("mode", "eod")
    suffix = "1450" if mode == "intraday" else "早8点"
    out_html = out_dir / f"小纵队选股_{d}_{suffix}.html"
    out_png = out_dir / f"小纵队选股_{d}_{suffix}.png"

    render_pick_html(pick_data, out_html)
    shot = screenshot.capture_png(out_html, out_png, width=1200, strict=strict)

    push_res: Optional[Dict[str, Any]] = None
    if push_wechat:
        push_log = store.load_cache("wechat_quant_push_log.json")
        push_key = f"{d}:{mode}"
        if skip_if_pushed and push_log.get(push_key, {}).get("ok"):
            push_res = {"ok": True, "skipped": True, "code": "SKIPPED_DUPLICATE", "detail": f"{push_key} 已推送过"}
        else:
            caption = build_pick_caption(pick_data)
            push_res = wechat_push.push_card_image(out_png, caption=caption)
            if push_res.get("ok"):
                push_log[push_key] = {"ok": True, "png": str(out_png), "ts": pick_data.get("generated_at")}
                store.save_cache("wechat_quant_push_log.json", push_log)

    return {"html": str(out_html), "png": str(out_png), "shot": shot, "push": push_res}
