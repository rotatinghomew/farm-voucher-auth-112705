"""命令行入口：加载 feeds、跑清算、按角色输出隐私视图。

示例：
    python3 -m redeem.cli --feeds feeds report
    python3 -m redeem.cli --feeds feeds store --operator p21 --site store-a
    python3 -m redeem.cli --feeds feeds holder --owner p65
    python3 -m redeem.cli --feeds feeds dispute --staff clerk-1 --txn t-1
    python3 -m redeem.cli --feeds feeds totals
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .engine import run_clearing
from .ingestion import FeedError, load_feeds
from .views import AccessController, AccessDenied, Principal, full_drill_report


def _print(payload) -> None:
    json.dump(payload, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write("\n")


def _build(feed_dir: Path):
    feeds = load_feeds(feed_dir)
    result = run_clearing(feeds)
    return result, AccessController(result)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="本地身份凭据核销服务 CLI")
    parser.add_argument("--feeds", default="feeds", help="合成资料目录")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("report", help="本地演练全量报告（含登记侧 owner，仅本机使用）")

    p_store = sub.add_parser("store", help="柜台视图：本站持有证明、预留与结算结果")
    p_store.add_argument("--operator", required=True)
    p_store.add_argument("--site", required=True)

    p_holder = sub.add_parser("holder", help="持证人视图：本人分品类余额")
    p_holder.add_argument("--owner", required=True)

    p_dispute = sub.add_parser("dispute", help="清算争议视图：按业务编号")
    p_dispute.add_argument("--staff", default="clerk-1")
    p_dispute.add_argument("--txn", required=True)

    p_totals = sub.add_parser("totals", help="清算总量视图：共同限额核对")
    p_totals.add_argument("--staff", default="clerk-1")

    p_audit = sub.add_parser("audit", help="清算事件审计轨迹")
    p_audit.add_argument("--staff", default="clerk-1")

    args = parser.parse_args(argv)
    try:
        result, controller = _build(Path(args.feeds))
    except (FeedError, FileNotFoundError) as exc:
        print(f"资料错误: {exc}", file=sys.stderr)
        return 2

    try:
        if args.command == "report":
            _print(full_drill_report(result))
        elif args.command == "store":
            _print(controller.store_view(Principal.store(args.operator), args.site))
        elif args.command == "holder":
            _print(controller.holder_view(
                Principal.holder(args.owner), args.owner
            ))
        elif args.command == "dispute":
            _print(controller.dispute_view(Principal.clearing(args.staff), args.txn))
        elif args.command == "totals":
            _print(controller.totals_view(Principal.clearing(args.staff)))
        elif args.command == "audit":
            _print({"decisions": controller.audit_decisions(Principal.clearing(args.staff))})
    except AccessDenied as exc:
        print(f"访问被拒绝: {exc}", file=sys.stderr)
        return 3
    except KeyError as exc:
        print(f"未找到: {exc}", file=sys.stderr)
        return 4
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
