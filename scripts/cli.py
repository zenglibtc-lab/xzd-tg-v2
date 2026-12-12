"""xzd-tg-v2 统一 CLI 入口（fetch / ingest-mcp / compute / render / run / intraday / backtest / migrate / journal / doctor）。"""
from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

# 确保 scripts/ 在 sys.path 中（支持从任意目录执行 python scripts/cli.py ...）
SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8", errors="replace")

from xzd import config, gates, store
from xzd.adapters import mcp_adapter, migrate_v1, public_http
from xzd.engine import backtest as bt_engine
from xzd.engine import rules as rules_engine
from xzd.engine import sentiment as si_engine
from xzd.render import card_builder, screenshot, wechat_push
from xzd.schema import MissingRequiredDataError, TemporalGateError, validate_date_str


def _signal_artifact_path(date: str) -> Path:
    return config.snapshots_dir() / f"{date}.signal.json"


def _decision_artifact_path(date: str, mode: str) -> Path:
    return config.snapshots_dir() / f"{date}.decision.{mode}.json"


def cmd_doctor(_args: argparse.Namespace) -> int:
    cfg = config.load_config()
    print("=== xzd-tg-v2 系统体检 (doctor) ===")
    print(f"Skill Root : {config.SKILL_ROOT}")
    print(f"Algo       : {cfg['algo_version']} | Default Mode: {cfg['default_mode']}")
    print(f"Python     : {sys.version.split()[0]}")
    try:
        import requests
        print(f"requests   : {requests.__version__} (OK)")
    except Exception as e:
        print(f"requests   : MISSING ({e})")
        return 1

    node = screenshot.find_node_executable()
    pw = screenshot.find_playwright_dir()
    browser = screenshot.find_browser_executable()
    print(f"Node.js    : {node or '未找到（将尝试纯浏览器无头截图兜底）'}")
    print(f"Playwright : {pw or '未找到'}")
    print(f"Browser    : {browser or '未找到'}")

    sigs = store.load_signals()
    print(f"signals.json: {len(sigs)} 条 ({sigs[0]['date'] if sigs else '空'} ~ {sigs[-1]['date'] if sigs else '空'})")

    try:
        latest = public_http.resolve_latest_trading_close(cfg)
        print(f"最新完整收盘日 (H-1 闸门): {latest}")
    except Exception as e:
        print(f"公开行情连通性探测异常: {e}")
        return 2
    return 0


def cmd_migrate(args: argparse.Namespace) -> int:
    src = Path(args.src).resolve()
    print(f"开始只读迁移: {src} -> {config.SKILL_ROOT}")
    res = migrate_v1.migrate_from_v1(src, enrich_online=not args.no_online)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0


def cmd_ingest_mcp(args: argparse.Namespace) -> int:
    d = validate_date_str(args.date)
    snap = mcp_adapter.ingest_mcp_snapshot(Path(args.snapshot), d)
    print(f"OK ingest-mcp date={d} indices={len(snap['indices'])} breadth={bool(snap.get('breadth'))}")
    return 0


def cmd_fetch(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    d = validate_date_str(args.date) if args.date else public_http.resolve_latest_trading_close(cfg)
    base = store.load_snapshot(d) if args.source == "hybrid" else None
    if args.source == "hybrid" and base is None:
        print(f"[INFO] {d} 无本地 MCP/迁移快照，自动以 public_http 全量拉取")
        src_mode = "public_http"
    else:
        src_mode = args.source
    snap = public_http.fetch_snapshot(d, base_snapshot=base, source_mode=src_mode, cfg=cfg)
    print(f"OK fetch date={d} source={snap['source_mode']} completeness={snap['audit']['completeness']}")
    for w in snap["audit"].get("warnings") or []:
        print(f"  [WARN] {w}")
    return 0


def cmd_compute(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    d = validate_date_str(args.date)
    snap = store.load_snapshot(d)
    if not snap:
        print(f"[FATAL] 缺少 {d} 快照，请先运行 fetch 或 ingest-mcp", file=sys.stderr)
        return 2

    kcache = store.load_cache("kline_cache.json")
    prior_sigs = store.load_signals()
    try:
        sig = si_engine.compute_signal(
            snap,
            prior_signals=prior_sigs,
            cfg=cfg,
            full_klines=kcache or snap.get("klines"),
            allow_partial_breadth=args.allow_partial_breadth,
        )
    except (MissingRequiredDataError, TemporalGateError) as e:
        print(f"[BLOCKED] {e}", file=sys.stderr)
        return 3

    prev_sig = next((s for s in reversed(prior_sigs) if s.get("date", "") < d), None)
    prev_dec = store.read_json(_decision_artifact_path(prev_sig["date"], args.mode)) if prev_sig else None
    decision = rules_engine.evaluate_all_rules(
        snap, sig, prev_signal=prev_sig, mode=args.mode, prev_decision=prev_dec, cfg=cfg
    )

    store.write_json_atomic(_signal_artifact_path(d), sig)
    store.write_json_atomic(_decision_artifact_path(d, args.mode), decision)
    if not sig.get("degraded"):
        store.upsert_signal(sig)
    else:
        print("[WARN] 本次为缺广度降级计算，按质量红线未写入 history/signals.json 标定池")

    print(
        f"OK compute date={d} mode={args.mode} SI={sig['si']} state={sig['state']} "
        f"cap={decision['position_cap']}% degraded={sig['degraded']}"
    )
    print("  结论:", decision["verdict"].replace("<b>", "").replace("</b>", ""))
    return 0


def cmd_render(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    d = validate_date_str(args.date)
    card_d = validate_date_str(args.card_date) if args.card_date else gates.now_cst().strftime("%Y-%m-%d")

    snap = store.load_snapshot(d)
    sig = store.read_json(_signal_artifact_path(d))
    if not sig:
        sig = next((s for s in store.load_signals() if s.get("date") == d), None)
    if not snap or not sig:
        print(f"[FATAL] 缺少 {d} 的快照或信号记录，请先运行 compute", file=sys.stderr)
        return 2

    decision = store.read_json(_decision_artifact_path(d, args.mode))
    if not decision or decision.get("mode") != args.mode:
        prior_sigs = store.load_signals()
        prev_sig = next((s for s in reversed(prior_sigs) if s.get("date", "") < d), None)
        prev_dec = store.read_json(_decision_artifact_path(prev_sig["date"], args.mode)) if prev_sig else None
        decision = rules_engine.evaluate_all_rules(
            snap, sig, prev_signal=prev_sig, mode=args.mode, prev_decision=prev_dec, cfg=cfg
        )
        store.write_json_atomic(_decision_artifact_path(d, args.mode), decision)

    card_data = card_builder.build_card_data(
        snap, sig, decision, store.load_signals(), card_date=card_d, mode=args.mode, cfg=cfg
    )

    suffix = f"_{args.mode}" if args.mode != "personal" else ""
    out_dir = config.cards_dir()
    data_path = out_dir / f"sense_{d}{suffix}.json"
    html_path = out_dir / f"小纵队体感_{d}{suffix}.html"
    png_path = out_dir / f"小纵队体感_{d}{suffix}.png"

    store.write_json_atomic(data_path, card_data)
    card_builder.render_html(card_data, html_path)
    print(f"OK html -> {html_path}")

    if not args.no_shot:
        res = screenshot.capture_png(html_path, png_path, width=cfg["render"]["width"], strict=args.strict)
        print(f"OK png  -> {png_path} ({res['stdout']})")
        if getattr(args, "push_wechat", False):
            push_log = store.load_cache("wechat_push_log.json")
            log_key = f"{d}:{args.mode}"
            if getattr(args, "skip_if_pushed", False) and push_log.get(log_key):
                print(f"[SKIP] {d} ({args.mode}) 已于 {push_log[log_key]} 推送过微信，跳过重复发送")
                return 0
            cap_txt = getattr(args, "caption", None) or wechat_push.build_default_caption(sig, decision)
            pres = wechat_push.push_card_image(png_path, caption=cap_txt)
            if pres["ok"]:
                push_log[log_key] = gates.now_cst().strftime("%Y-%m-%d %H:%M:%S")
                store.save_cache("wechat_push_log.json", push_log)
                print(f"OK push -> 微信已送达 ({pres['detail']})")
            else:
                print(f"[WARN] 微信推送失败 ({pres['code']}): {pres['detail']}", file=sys.stderr)
                return 4
    return 0


def cmd_push(args: argparse.Namespace) -> int:
    if getattr(args, "refresh", False):
        rres = wechat_push.refresh_wechat_token()
        print(rres["detail"])
        if not rres["ok"] and not args.image and not args.date:
            return 4
    d = validate_date_str(args.date) if args.date else public_http.resolve_latest_trading_close(config.load_config())
    suffix = f"_{args.mode}" if args.mode != "personal" else ""
    png_path = Path(args.image).resolve() if args.image else (config.cards_dir() / f"小纵队体感_{d}{suffix}.png")
    push_log = store.load_cache("wechat_push_log.json")
    log_key = f"{d}:{args.mode}"
    if getattr(args, "skip_if_pushed", False) and push_log.get(log_key):
        print(f"[SKIP] {d} ({args.mode}) 已于 {push_log[log_key]} 推送过微信，跳过重复发送")
        return 0
    sig = store.read_json(_signal_artifact_path(d)) or next((s for s in store.load_signals() if s.get("date") == d), {})
    decision = store.read_json(_decision_artifact_path(d, args.mode)) or {}
    cap_txt = args.caption
    if cap_txt is None and sig and decision:
        cap_txt = wechat_push.build_default_caption(sig, decision)
    pres = wechat_push.push_card_image(png_path, caption=cap_txt)
    if pres["ok"]:
        push_log[log_key] = gates.now_cst().strftime("%Y-%m-%d %H:%M:%S")
        store.save_cache("wechat_push_log.json", push_log)
        print(f"OK push -> {png_path} ({pres['detail']})")
        return 0
    print(f"[FAIL] 微信推送未成功 ({pres['code']}): {pres['detail']}", file=sys.stderr)
    return 4


def cmd_run(args: argparse.Namespace) -> int:
    cfg = config.load_config()
    d = validate_date_str(args.date) if args.date else public_http.resolve_latest_trading_close(cfg)
    rc_fetch = cmd_fetch(argparse.Namespace(date=d, source=args.source))
    if rc_fetch != 0:
        return rc_fetch
    rc_comp = cmd_compute(argparse.Namespace(
        date=d, mode=args.mode, allow_partial_breadth=args.allow_partial_breadth
    ))
    if rc_comp != 0:
        return rc_comp
    return cmd_render(argparse.Namespace(
        date=d,
        card_date=args.card_date,
        mode=args.mode,
        strict=args.strict,
        no_shot=args.no_shot,
        push_wechat=getattr(args, "push_wechat", False),
        skip_if_pushed=getattr(args, "skip_if_pushed", False),
        caption=getattr(args, "caption", None),
    ))


def cmd_intraday(_args: argparse.Namespace) -> int:
    cfg = config.load_config()
    live = public_http.fetch_intraday_live(cfg)
    print(f"=== 盘中快诊（只读不落库）{live['time']} ===")
    for idx in live["indices"]:
        print(f"  {idx['name']}: {idx['price']} ({idx['pct']:+.2f}%)")
    b = live["breadth"]
    print(f"  全市场广度: 涨 {b['up']} / 跌 {b['down']} / 平 {b['flat']} (上涨占比 {b['up_ratio']}%)")
    print(f"  涨跌停实时: 涨停 {live.get('uplimit')} 家 / 跌停 {live.get('dnlimit')} 家")
    m = live.get("intraday_etf_510300")
    if m:
        flag = "⚠️ 拉锯显著" if (m["cross"] >= 3 and m["close_pos"] < 60) else "正常波动"
        print(f"  510300 分时拉锯: 穿越 {m['cross']} 次 | 当前处于日内 {m['close_pos']}% 位 | 振幅 {m['amplitude']}% → {flag}")
    else:
        print("  510300 分时: 暂无当日有效分钟线")
    return 0


def cmd_backtest(args: argparse.Namespace) -> int:
    res = bt_engine.run_backtest(years=args.years)
    rep = res["report"]
    print(f"OK backtest -> {res['md_path']}")
    print(f"  Z因子触发: {rep['z_factor']['events_count']} 次 | 汇总: {rep['z_factor']['summary']}")
    print(f"  周线MA5信号: {rep['weekly_ma5']['signals_count']} 次 | 汇总: {rep['weekly_ma5']['summary']}")
    return 0


def cmd_journal(args: argparse.Namespace) -> int:
    trades = store.load_journal()
    if args.j_cmd == "add":
        rec = {
            "ts": gates.now_cst().strftime("%Y-%m-%d %H:%M:%S"),
            "date": args.date or gates.now_cst().strftime("%Y-%m-%d"),
            "action": args.action.upper(),
            "symbol": args.symbol,
            "reason": args.reason,
            "si": args.si,
            "cap": args.cap,
            "position_after": args.pos_after,
            "pnl_pct": args.pnl_pct,
        }
        trades.append(rec)
        store.save_journal(trades)
        print("OK journal added:", json.dumps(rec, ensure_ascii=False))
        return 0
    if args.j_cmd == "list":
        for t in trades[-20:]:
            print(f"  [{t['date']}] {t['action']} {t['symbol']} SI={t.get('si')} cap={t.get('cap')}% | {t['reason']}")
        print(f"共 {len(trades)} 条记录")
        return 0
    if args.j_cmd == "stats":
        total = len(trades)
        over_cap = sum(
            1 for t in trades
            if t.get("position_after") is not None and t.get("cap") is not None and t["position_after"] > t["cap"]
        )
        pnls = [t["pnl_pct"] for t in trades if t.get("pnl_pct") is not None]
        avg_pnl = round(sum(pnls) / len(pnls), 2) if pnls else None
        wins = sum(1 for p in pnls if p > 0)
        print(f"复盘统计: 总笔数={total} | 违规超上限={over_cap} | 已结算={len(pnls)} 胜率={round(wins/len(pnls)*100,1) if pnls else '—'}% 均盈亏={avg_pnl}%")
        return 0
    return 1


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="xzd-tg-v2", description="小纵队投顾决策系统 v2.0-open")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("doctor", help="环境与数据源体检")

    p_mig = sub.add_parser("migrate", help="从一代 xzd-tg 只读迁移并重算对齐 v2.0-open")
    p_mig.add_argument("--from", dest="src", required=True)
    p_mig.add_argument("--no-online", action="store_true")

    p_mcp = sub.add_parser("ingest-mcp", help="接入 MCP 快照 JSON")
    p_mcp.add_argument("--date", required=True)
    p_mcp.add_argument("--snapshot", required=True)

    p_fetch = sub.add_parser("fetch", help="拉取指定交易日完整收盘快照")
    p_fetch.add_argument("--date", default=None)
    p_fetch.add_argument("--source", choices=("public_http", "hybrid"), default="hybrid")

    p_comp = sub.add_parser("compute", help="计算 SI 与十条铁律决策")
    p_comp.add_argument("--date", required=True)
    p_comp.add_argument("--mode", choices=("personal", "compliant"), default="personal")
    p_comp.add_argument("--allow-partial-breadth", action="store_true")

    p_ren = sub.add_parser("render", help="生成体感卡片 HTML 与 PNG")
    p_ren.add_argument("--date", required=True)
    p_ren.add_argument("--card-date", default=None)
    p_ren.add_argument("--mode", choices=("personal", "compliant"), default="personal")
    p_ren.add_argument("--strict", action="store_true")
    p_ren.add_argument("--no-shot", action="store_true")
    p_ren.add_argument("--push-wechat", action="store_true", help="出图后通过 wechat-clawbot-push 推送到微信")
    p_ren.add_argument("--skip-if-pushed", action="store_true", help="若该交易日已成功推送过微信则跳过（防周末/节假日重复）")
    p_ren.add_argument("--caption", default=None)

    p_run = sub.add_parser("run", help="全链路一键出卡（自动校准最近收盘日）")
    p_run.add_argument("--date", default=None)
    p_run.add_argument("--card-date", default=None)
    p_run.add_argument("--source", choices=("public_http", "hybrid"), default="hybrid")
    p_run.add_argument("--mode", choices=("personal", "compliant"), default="personal")
    p_run.add_argument("--allow-partial-breadth", action="store_true")
    p_run.add_argument("--strict", action="store_true")
    p_run.add_argument("--no-shot", action="store_true")
    p_run.add_argument("--push-wechat", action="store_true", help="出卡审计通过后推送真实图片到微信")
    p_run.add_argument("--skip-if-pushed", action="store_true", help="若该交易日已成功推送过微信则跳过（防周末/节假日重复）")
    p_run.add_argument("--caption", default=None)

    p_push = sub.add_parser("push", help="将已生成的体感长图推送至微信（wechat-clawbot-push）")
    p_push.add_argument("--date", default=None)
    p_push.add_argument("--mode", choices=("personal", "compliant"), default="personal")
    p_push.add_argument("--image", default=None)
    p_push.add_argument("--caption", default=None)
    p_push.add_argument("--skip-if-pushed", action="store_true")
    p_push.add_argument("--refresh", action="store_true", help="先调用 35 秒长轮询刷新微信 context_token")

    sub.add_parser("intraday", help="盘中卖点与分时拉锯快诊（只读不落库）")

    p_bt = sub.add_parser("backtest", help="运行 3 年期实证回测")
    p_bt.add_argument("--years", type=int, default=3)

    p_j = sub.add_parser("journal", help="实盘复盘日志")
    jsub = p_j.add_subparsers(dest="j_cmd", required=True)
    ja = jsub.add_parser("add")
    ja.add_argument("--date", default=None)
    ja.add_argument("--action", required=True)
    ja.add_argument("--symbol", required=True)
    ja.add_argument("--reason", required=True)
    ja.add_argument("--si", type=float, default=None)
    ja.add_argument("--cap", type=int, default=None)
    ja.add_argument("--pos-after", type=int, default=None)
    ja.add_argument("--pnl-pct", type=float, default=None)
    jsub.add_parser("list")
    jsub.add_parser("stats")

    return ap


def main() -> int:
    ap = build_parser()
    args = ap.parse_args()
    dispatch = {
        "doctor": cmd_doctor,
        "migrate": cmd_migrate,
        "ingest-mcp": cmd_ingest_mcp,
        "fetch": cmd_fetch,
        "compute": cmd_compute,
        "render": cmd_render,
        "run": cmd_run,
        "push": cmd_push,
        "intraday": cmd_intraday,
        "backtest": cmd_backtest,
        "journal": cmd_journal,
    }
    return dispatch[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
