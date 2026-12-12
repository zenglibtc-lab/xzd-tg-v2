"""三船量化选股 CLI 入口：
- 初始化数据底座：python scripts/xzd/quant/cli.py bootstrap
- 全量历史实证校准：python scripts/xzd/quant/cli.py research
- 早 8 点收盘确认版出卡并推微信：python scripts/xzd/quant/cli.py pick --mode eod --strict --push-wechat --skip-if-pushed
- 14:50 尾盘实时版出卡并推微信：python scripts/xzd/quant/cli.py pick --mode intraday --strict --push-wechat --skip-if-pushed
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from xzd.quant import bootstrap as qboot  # noqa: E402
from xzd.quant import picker as qpick  # noqa: E402
from xzd.quant import render as qren  # noqa: E402
from xzd.quant import research as qres  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser(description="小纵队 A股量化温度 × 行业轮动 × 三船选股 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    sub.add_parser("bootstrap", help="拉取全A历史日K与PIT财务数据底座")

    p_res = sub.add_parser("research", help="运行2022-2026温度、行业因子与三船选股回测校准")
    p_res.add_argument("--oos-split", default="2025-01-01")

    p_pick = sub.add_parser("pick", help="运行每日选股（早8点收盘版 / 14:50尾盘实时版）")
    p_pick.add_argument("--mode", choices=["eod", "intraday"], default="eod")
    p_pick.add_argument("--date", default=None, help="指定历史日期（仅 eod 模式）")
    p_pick.add_argument("--no-sync", action="store_true", help="跳过日更增量拉取")
    p_pick.add_argument("--strict", action="store_true", help="严格空卡审计")
    p_pick.add_argument("--push-wechat", action="store_true", help="推送截图至微信")
    p_pick.add_argument("--skip-if-pushed", action="store_true", help="同日同模式已推则跳过")

    args = ap.parse_args()
    if args.cmd == "bootstrap":
        qboot.main()
        return 0
    if args.cmd == "research":
        qres.main(oos_split=args.oos_split)
        return 0
    if args.cmd == "pick":
        data = qpick.run_picker(
            mode=args.mode,
            target_date=args.date,
            sync_eod=(not args.no_sync),
        )
        out = qren.render_and_push_pick_card(
            data,
            strict=args.strict,
            push_wechat=args.push_wechat,
            skip_if_pushed=args.skip_if_pushed,
        )
        m = data["market"]
        print(f"OK pick mode={args.mode} date={data['date']} T={m['temperature']}({m['zone']}·{m['trend']}) featured={len(data['featured'])} watch={len(data['watchlist'])}")
        print(f"OK html -> {out['html']}")
        print(f"OK png  -> {out['png']} ({out['shot']['stdout'].strip()})")
        if out["push"]:
            pr = out["push"]
            if pr.get("skipped"):
                print(f"OK push -> {pr['detail']}")
            elif pr.get("ok"):
                print(f"OK push -> 微信已送达 ({pr.get('detail','')})")
            else:
                print(f"WARN push failed [{pr.get('code')}]: {pr.get('detail','')}", file=sys.stderr)
                return 4
        return 0
    return 1


if __name__ == "__main__":
    sys.exit(main())
