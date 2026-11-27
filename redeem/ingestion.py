"""只读加载各来源的合成 JSON 资料并做来源间引用校验。

资料目录布局见 feeds/index.json。所有数据都是本地演练数据；本模块不做任何
核销决策，只负责把各来源标识（credential、local_ref、settlement_ref）按
来源各自的命名空间装入内存。
"""

from __future__ import annotations

import json
from pathlib import Path

from .models import CredentialGeneration, EntitlementLedger, MerchantTerm, Presentation

FEED_NAMES = (
    "entitlements",
    "presentations",
    "counter_events",
    "credential_changes",
    "merchant_terms",
)


class FeedError(ValueError):
    """资料缺失字段或来源间引用无法闭合时抛出。"""


def _read(feed_dir: Path, name: str) -> list[dict]:
    path = feed_dir / f"{name}.json"
    if not path.exists():
        raise FeedError(f"缺少资料文件: {path}")
    rows = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise FeedError(f"{name}.json 应为 JSON 数组")
    return rows


def _check_references(rows_by_name: dict[str, list[dict]]) -> None:
    entitlements = {
        (row["credential"], row["id"]) for row in rows_by_name["entitlements"]
    }
    ent_ids = {row["id"] for row in rows_by_name["entitlements"]}
    presentation_keys = {
        (row["transaction"], row["site"], row["id"])
        for row in rows_by_name["presentations"]
    }

    for row in rows_by_name["presentations"]:
        ref = (row["credential"], row["settlement_ref"])
        if ref not in entitlements:
            raise FeedError(f"presentation {row['id']} 的凭据/资格引用无法闭合: {ref}")

    for row in rows_by_name["counter_events"]:
        ref = (row["transaction"], row["site"], row["proof"])
        if ref not in presentation_keys:
            raise FeedError(f"counter event {row['id']} 的持证证明引用无法闭合: {ref}")
        if row["occurred"] > row["received"]:
            raise FeedError(f"counter event {row['id']} 的发生时刻晚于收到时刻")

    for row in rows_by_name["credential_changes"]:
        if row["entitlement"] not in ent_ids:
            raise FeedError(f"credential change {row['id']} 引用了未知资格")
        ref = (row["credential"], row["entitlement"])
        if ref not in entitlements:
            raise FeedError(f"credential change {row['id']} 的凭据引用无法闭合: {ref}")
        if row["effect_at"] > row["seen"]:
            raise FeedError(f"credential change {row['id']} 的生效时刻晚于知悉时刻")


def load_feeds(feed_dir: str | Path) -> dict[str, list[dict]]:
    feed_dir = Path(feed_dir)
    rows_by_name = {name: _read(feed_dir, name) for name in FEED_NAMES}
    _check_references(rows_by_name)
    return rows_by_name


def build_presentations(rows: list[dict]) -> dict[str, Presentation]:
    return {
        row["id"]: Presentation(
            id=row["id"],
            credential=row["credential"],
            site=row["site"],
            transaction=row["transaction"],
            local_ref=row["local_ref"],
            settlement_ref=row["settlement_ref"],
            proof_time=row["proof_time"],
        )
        for row in rows
    }


def build_terms(rows: list[dict]) -> list[MerchantTerm]:
    return [
        MerchantTerm(
            id=row["id"],
            site=row["site"],
            season=row["season"],
            product=row["product"],
            operator=row["operator"],
            active_to=row["active_to"],
        )
        for row in rows
    ]


def build_ledgers(rows: list[dict]) -> dict[str, EntitlementLedger]:
    """同一资格 id 可出现多行（新旧凭据代次），合并为同一份额账。"""
    ledgers: dict[str, EntitlementLedger] = {}
    for row in rows:
        ledger = ledgers.get(row["id"])
        if ledger is None:
            ledger = EntitlementLedger(
                id=row["id"],
                owner=row["owner"],
                season=row["season"],
                product=row["product"],
                ceiling=row["ceiling"],
            )
            ledgers[row["id"]] = ledger
        else:
            if (ledger.owner, ledger.season, ledger.product, ledger.ceiling) != (
                row["owner"],
                row["season"],
                row["product"],
                row["ceiling"],
            ):
                raise FeedError(f"资格 {row['id']} 的跨行归属/限额不一致")
        if row["credential"] in ledger.generations:
            raise FeedError(f"资格 {row['id']} 的凭据 {row['credential']} 重复登记")
        ledger.generations[row["credential"]] = CredentialGeneration(
            credential=row["credential"], issued=row["issued"]
        )
    return ledgers
