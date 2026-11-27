"""测试辅助：在内存里复制/改写 feeds，构造合成场景。"""

from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# 支持 `python3 -I`（隔离模式，忽略 PYTHONPATH/当前目录）运行测试。
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

FEED_DIR = ROOT / "feeds"


def load_fixture_feeds() -> dict[str, list[dict]]:
    names = (
        "entitlements",
        "presentations",
        "counter_events",
        "credential_changes",
        "merchant_terms",
    )
    return {
        name: json.loads((FEED_DIR / f"{name}.json").read_text(encoding="utf-8"))
        for name in names
    }


def clone(feeds: dict[str, list[dict]]) -> dict[str, list[dict]]:
    return copy.deepcopy(feeds)


def find(rows: list[dict], **criteria) -> dict:
    for row in rows:
        if all(row.get(key) == value for key, value in criteria.items()):
            return row
    raise KeyError(f"找不到记录: {criteria}")


def remove(rows: list[dict], **criteria) -> None:
    target = find(rows, **criteria)
    rows.remove(target)


def add_event(
    feeds: dict[str, list[dict]],
    event_id: str,
    transaction: str,
    kind: str,
    quantity: int,
    occurred: int,
    received: int,
) -> None:
    proof = find(feeds["presentations"], transaction=transaction)
    feeds["counter_events"].append({
        "id": event_id,
        "transaction": transaction,
        "site": proof["site"],
        "proof": proof["id"],
        "kind": kind,
        "quantity": quantity,
        "occurred": occurred,
        "received": received,
    })
