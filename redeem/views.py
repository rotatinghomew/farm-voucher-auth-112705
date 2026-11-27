"""按角色裁剪的查询视图与访问控制。

身份边界
--------
* ``owner``（如 p65）只出现在登记资料和持证人本人视图中；柜台视图、清算
  争议视图和总量视图一律不输出 owner。
* 柜台只按本站 ``site`` 看到 local_ref、本站预留与本站结算结果，拿不到
  settlement_ref/credential，也查不到其他站点的记录。
* 清算人员按业务编号（transaction）查争议时，只能看到该交易的事件轨迹和
  对应资格的清算数字，不显示当事人身份。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from .models import TxnRecord, TxnState
from .engine import ClearingResult

PrincipalKind = Literal["store", "holder", "clearing"]


class AccessDenied(PermissionError):
    """主体无权访问该视图或该范围。"""


@dataclass(frozen=True)
class Principal:
    kind: PrincipalKind
    identifier: str          # store: operator 身份引用；holder: owner；clearing: 工号

    @classmethod
    def store(cls, operator: str) -> "Principal":
        return cls("store", operator)

    @classmethod
    def holder(cls, owner: str) -> "Principal":
        return cls("holder", owner)

    @classmethod
    def clearing(cls, staff_id: str = "clerk-1") -> "Principal":
        return cls("clearing", staff_id)


class AccessController:
    def __init__(self, result: ClearingResult) -> None:
        self.result = result
        # operator -> 该身份获准办理的站点集合（来自网点协议）
        self._operator_sites: dict[str, set[str]] = {}
        for term in result.terms:
            self._operator_sites.setdefault(term.operator, set()).add(term.site)
        self._owners = {ledger.owner for ledger in result.ledgers.values()}

    # ------------------------------------------------------------------ #
    def authorize_store(self, principal: Principal, site: str) -> None:
        if principal.kind != "store":
            raise AccessDenied("仅网点柜台身份可访问柜台视图")
        sites = self._operator_sites.get(principal.identifier, set())
        if site not in sites:
            raise AccessDenied(
                f"操作员 {principal.identifier} 未获准在 {site} 办理业务"
            )

    def authorize_holder(self, principal: Principal, owner: str) -> None:
        if principal.kind != "holder" or principal.identifier != owner:
            raise AccessDenied("持证人入口只能查询本人的份额")
        if owner not in self._owners:
            raise AccessDenied(f"登记资料中没有 {owner} 的资格")

    @staticmethod
    def authorize_clearing(principal: Principal) -> None:
        if principal.kind != "clearing":
            raise AccessDenied("仅清算人员可访问清算视图")

    # ------------------------------------------------------------------ #
    # 柜台视图：本站 local_ref、预留与实际结算，无 owner / 资格编号
    # ------------------------------------------------------------------ #
    def store_view(self, principal: Principal, site: str) -> dict:
        self.authorize_store(principal, site)
        proofs = [
            {
                "proof": p.id,
                "local_ref": p.local_ref,
                "transaction": p.transaction,
                "product": self.result.ledgers[p.settlement_ref].product,
                "season": self.result.ledgers[p.settlement_ref].season,
                "proof_time": p.proof_time,
            }
            for p in self.result.presentations.values()
            if p.site == site
        ]
        transactions = [
            self._txn_public(txn)
            for txn in sorted(
                self.result.site_transactions(site), key=lambda t: t.transaction
            )
        ]
        return {"site": site, "operator": principal.identifier,
                "presentations": sorted(proofs, key=lambda r: r["proof_time"]),
                "transactions": transactions}

    @staticmethod
    def _txn_public(txn: TxnRecord) -> dict:
        return {
            "transaction": txn.transaction,
            "proof": txn.proof,
            "local_ref": txn.local_ref,
            "product": txn.product,
            "season": txn.season,
            "state": txn.state.value,
            "reserve_quantity": txn.reserve_qty,
            "delivered_quantity": txn.delivered_qty,
            "returned_quantity": txn.returned_qty,
            "settled_quantity": txn.decided_quantity if txn.state == TxnState.SETTLED else 0,
            "deny_reason": txn.deny_reason,
            "event_trail": list(txn.events),
            "close_request_pending": txn.state == TxnState.CLOSE_REQUESTED,
        }

    # ------------------------------------------------------------------ #
    # 持证人视图：本人分品类余额，不出现任何网点/柜台引用
    # ------------------------------------------------------------------ #
    def holder_view(self, principal: Principal, owner: str) -> dict:
        self.authorize_holder(principal, owner)
        balances = []
        for ledger in sorted(
            self.result.ledger_of_owner(owner), key=lambda lg: (lg.season, lg.product)
        ):
            balances.append({
                "entitlement": ledger.id,
                "season": ledger.season,
                "product": ledger.product,
                "ceiling": ledger.ceiling,
                "reserved": ledger.reserved,
                "settled_net": ledger.net_settled,
                "returned": ledger.returned,
                "available": ledger.available,
                "withdrawn": ledger.withdrawn_at is not None,
                "credentials": [
                    {
                        "credential": gen.credential,
                        "issued": gen.issued,
                        "active": gen.stopped_at is None,
                        "stopped_at": gen.stopped_at,
                    }
                    for gen in sorted(ledger.generations.values(), key=lambda g: g.issued)
                ],
            })
        return {"owner": owner, "balances": balances}

    # ------------------------------------------------------------------ #
    # 清算争议视图：按业务编号，不显示当事人身份
    # ------------------------------------------------------------------ #
    def dispute_view(self, principal: Principal, business_no: str) -> dict:
        self.authorize_clearing(principal)
        txn = self.result.transactions.get(business_no)
        if txn is None:
            raise KeyError(f"未知业务编号 {business_no}")
        ledger = self.result.ledgers[txn.entitlement_id]
        trail = [
            {
                "event_id": d.event_id,
                "kind": d.kind,
                "occurred": d.occurred,
                "received": d.received,
                "decision": d.decision.value,
                "reason": d.reason,
                "detail": d.detail,
            }
            for d in self.result.decisions
            if d.transaction == business_no
        ]
        # 只给本交易相关的份额快照，避免顺带出同资格其他交易的明细。
        txn_events = set(txn.events)
        snapshots = [
            {
                "at_event": s.at_event,
                "received": s.received,
                "reserved": s.reserved,
                "settled_gross": s.settled_gross,
                "returned": s.returned,
                "available": s.available,
                "withdrawn": s.withdrawn,
            }
            for s in self.result.snapshots
            if s.entitlement_id == ledger.id and s.at_event in txn_events
        ]
        return {
            "business_no": business_no,
            "site": txn.site,
            "entitlement_id": txn.entitlement_id,
            "product": txn.product,
            "season": txn.season,
            "state": txn.state.value,
            "reserve_quantity": txn.reserve_qty,
            "delivered_quantity": txn.delivered_qty,
            "returned_quantity": txn.returned_qty,
            "settled_quantity": txn.decided_quantity,
            "deny_reason": txn.deny_reason,
            "event_trail": trail,
            "share_snapshots": snapshots,
            "ledger_totals": {
                "ceiling": ledger.ceiling,
                "reserved": ledger.reserved,
                "settled_gross": ledger.settled_gross,
                "returned": ledger.returned,
                "settled_net": ledger.net_settled,
                "available": ledger.available,
                "withdrawn": ledger.withdrawn_at is not None,
            },
        }

    # ------------------------------------------------------------------ #
    # 总量视图：推广站/清算方核对共同限额，按资格编号，无 owner
    # ------------------------------------------------------------------ #
    def totals_view(self, principal: Principal) -> dict:
        self.authorize_clearing(principal)
        items = []
        for ledger in sorted(self.result.ledgers.values(), key=lambda lg: lg.id):
            items.append({
                "entitlement_id": ledger.id,
                "season": ledger.season,
                "product": ledger.product,
                "ceiling": ledger.ceiling,
                "reserved": ledger.reserved,
                "settled_gross": ledger.settled_gross,
                "returned": ledger.returned,
                "settled_net": ledger.net_settled,
                "available": ledger.available,
                "withdrawn": ledger.withdrawn_at is not None,
                "credential_generations": [
                    {"credential": g.credential, "active": g.stopped_at is None,
                     "stopped_at": g.stopped_at}
                    for g in sorted(ledger.generations.values(), key=lambda g: g.issued)
                ],
            })
        return {"entitlements": items}

    # ------------------------------------------------------------------ #
    def audit_decisions(self, principal: Principal) -> list[dict]:
        """清算方全量事件审计轨迹（不含 owner）。"""
        self.authorize_clearing(principal)
        return [
            {
                "event_id": d.event_id,
                "kind": d.kind,
                "transaction": d.transaction,
                "site": d.site,
                "occurred": d.occurred,
                "received": d.received,
                "decision": d.decision.value,
                "reason": d.reason,
                "detail": d.detail,
            }
            for d in self.result.decisions
        ]


def full_drill_report(result: ClearingResult) -> dict:
    """本地演练管理员报告：含登记侧 owner，仅用于本机核对，不对外暴露。"""
    return {
        "ledgers": [
            {
                "entitlement_id": ledger.id,
                "owner": ledger.owner,
                "season": ledger.season,
                "product": ledger.product,
                "ceiling": ledger.ceiling,
                "reserved": ledger.reserved,
                "settled_gross": ledger.settled_gross,
                "returned": ledger.returned,
                "settled_net": ledger.net_settled,
                "available": ledger.available,
                "withdrawn": ledger.withdrawn_at is not None,
                "credentials": [
                    {"credential": g.credential, "issued": g.issued,
                     "stopped_at": g.stopped_at}
                    for g in sorted(ledger.generations.values(), key=lambda g: g.issued)
                ],
            }
            for ledger in sorted(result.ledgers.values(), key=lambda lg: lg.id)
        ],
        "transactions": [
            {
                "transaction": txn.transaction,
                "site": txn.site,
                "entitlement_id": txn.entitlement_id,
                "credential": txn.credential,
                "local_ref": txn.local_ref,
                "state": txn.state.value,
                "reserve_quantity": txn.reserve_qty,
                "delivered_quantity": txn.delivered_qty,
                "returned_quantity": txn.returned_qty,
                "settled_quantity": txn.decided_quantity,
                "deny_reason": txn.deny_reason,
                "events": list(txn.events),
            }
            for txn in sorted(result.transactions.values(), key=lambda t: t.transaction)
        ],
        "changes": list(result.change_log),
        "decisions": [
            {
                "event_id": d.event_id,
                "kind": d.kind,
                "transaction": d.transaction,
                "decision": d.decision.value,
                "reason": d.reason,
                "detail": d.detail,
            }
            for d in result.decisions
        ],
    }
