"""份额清算引擎：按资料到达顺序处理凭据变更与柜台事件。

处理顺序原则
------------
* 柜台事件按 ``received``（清算方收到时刻）处理，凭据变更按 ``seen`` 处理；
  同一时刻先应用登记机构变更，再处理柜台请求。这样晚到的交货/撤销不会改写
  其他网点在等待期间已经拿到的预留判定。
* 业务是否合规用事件自身的 ``occurred`` / 变更的 ``effect_at`` 判断，
  到达顺序只决定清算方"当时知道什么"。

份额原则
--------
* 每个资格 id 一条独立份额账，不同品类、不同季节互不混算；
* 预留占用 available，交货只按实际数量结算，余量在交货确认后恢复；
* 撤销申请（close）本身不释放份额，只有 not_delivered 或实际交货才结清；
* 退货只回调同一资格已结算的部分，撤项资格的 available 始终为 0。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

from .models import (
    Decision,
    DenyReason,
    EntitlementLedger,
    EventDecision,
    MerchantTerm,
    Presentation,
    Snapshot,
    TxnRecord,
    TxnState,
)


@dataclass
class ClearingResult:
    ledgers: dict[str, EntitlementLedger]
    transactions: dict[str, TxnRecord]
    decisions: list[EventDecision]
    snapshots: list[Snapshot]
    change_log: list[dict]
    presentations: dict[str, Presentation]
    terms: list[MerchantTerm]

    def ledger_of_owner(self, owner: str) -> list[EntitlementLedger]:
        return [ledger for ledger in self.ledgers.values() if ledger.owner == owner]

    def site_transactions(self, site: str) -> list[TxnRecord]:
        return [txn for txn in self.transactions.values() if txn.site == site]


@dataclass
class _StreamItem:
    processing_time: int
    seq: int                    # 同刻次序：变更在前，柜台事件在后
    kind: str                   # "change" 或 counter event kind
    payload: dict


class ClearingEngine:
    def __init__(
        self,
        ledgers: dict[str, EntitlementLedger],
        presentations: dict[str, Presentation],
        terms: list[MerchantTerm],
    ) -> None:
        self.ledgers = ledgers
        self.presentations = presentations
        self.terms = terms
        self.transactions: dict[str, TxnRecord] = {}
        self.decisions: list[EventDecision] = []
        self.snapshots: list[Snapshot] = []
        self.change_log: list[dict] = []

    # ------------------------------------------------------------------ #
    # 入口
    # ------------------------------------------------------------------ #
    def run(
        self,
        counter_events: list[dict],
        credential_changes: list[dict],
    ) -> ClearingResult:
        stream: list[_StreamItem] = []
        for row in credential_changes:
            stream.append(_StreamItem(row["seen"], 0, "change", row))
        for row in counter_events:
            stream.append(_StreamItem(row["received"], 1, row["kind"], row))
        stream.sort(key=lambda item: (item.processing_time, item.seq, item.payload["id"]))

        for item in stream:
            if item.kind == "change":
                self._apply_change(item.payload)
            else:
                self._handle_counter_event(item.payload)
        return ClearingResult(
            ledgers=self.ledgers,
            transactions=self.transactions,
            decisions=self.decisions,
            snapshots=self.snapshots,
            change_log=self.change_log,
            presentations=self.presentations,
            terms=self.terms,
        )

    # ------------------------------------------------------------------ #
    # 登记机构变更
    # ------------------------------------------------------------------ #
    def _apply_change(self, row: dict) -> None:
        ledger = self.ledgers[row["entitlement"]]
        generation = ledger.generations.get(row["credential"])
        if generation is None:
            # 引用校验阶段已保证不会发生，保留防御性分支。
            raise ValueError(f"变更 {row['id']} 指向未知凭据 {row['credential']}")
        generation.stopped_at = row["effect_at"]
        generation.stop_change = row["id"]

        entry = {
            "change_id": row["id"],
            "change": row["change"],
            "entitlement_id": ledger.id,
            "credential": row["credential"],
            "effect_at": row["effect_at"],
            "seen": row["seen"],
        }
        if row["change"] == "withdraw_entitlement":
            ledger.withdrawn_at = row["effect_at"]
            ledger.withdraw_change = row["id"]
        # lost_and_replaced / withdraw 都不触碰在途预留：
        # 已发往网点、去向未明的正当预留继续占用份额。
        self.change_log.append(entry)
        self._snapshot(row["id"], row["seen"], ledger)

    # ------------------------------------------------------------------ #
    # 柜台事件分发
    # ------------------------------------------------------------------ #
    def _handle_counter_event(self, row: dict) -> None:
        kind = row["kind"]
        if kind == "reserve":
            decision = self._handle_reserve(row)
        elif kind == "deliver":
            decision = self._handle_deliver(row)
        elif kind == "not_delivered":
            decision = self._handle_not_delivered(row)
        elif kind == "close":
            decision = self._handle_close(row)
        elif kind == "return":
            decision = self._handle_return(row)
        else:
            decision = EventDecision(
                row["id"], kind, row["transaction"], row["site"],
                row["occurred"], row["received"], Decision.DENIED,
                reason="unknown_event_kind",
            )
        self.decisions.append(decision)

    # ------------------------------------------------------------------ #
    # reserve：备货预留
    # ------------------------------------------------------------------ #
    def _handle_reserve(self, row: dict) -> EventDecision:
        presentation = self.presentations.get(row["proof"])
        if presentation is None or presentation.site != row["site"] \
                or presentation.transaction != row["transaction"]:
            return self._deny(row, DenyReason.UNKNOWN_PRESENTATION)

        ledger = self.ledgers.get(presentation.settlement_ref)
        if ledger is None:
            return self._deny(row, DenyReason.UNKNOWN_PRESENTATION)

        existing = self.transactions.get(row["transaction"])
        if existing is not None and existing.state != TxnState.DENIED:
            return self._deny(row, "duplicate_reserve", "同一交易重复预留")

        txn = TxnRecord(
            transaction=row["transaction"],
            site=row["site"],
            proof=row["proof"],
            local_ref=presentation.local_ref,
            entitlement_id=ledger.id,
            credential=presentation.credential,
            product=ledger.product,
            season=ledger.season,
            reserve_qty=row["quantity"],
            reserve_occurred=row["occurred"],
            events=[row["id"]],
        )
        self.transactions[row["transaction"]] = txn

        term = self._active_term(row["site"], ledger.season, ledger.product, row["occurred"])
        if term is None:
            return self._deny_reserve(row, txn, DenyReason.NO_TERM)

        # 停用判断看业务发生时刻：停用后不得再获得新预留。
        if ledger.withdrawn_at is not None and row["occurred"] >= ledger.withdrawn_at:
            return self._deny_reserve(row, txn, DenyReason.ENTITLEMENT_WITHDRAWN)

        generation = ledger.generations.get(presentation.credential)
        if generation is None:
            return self._deny_reserve(row, txn, DenyReason.UNKNOWN_PRESENTATION)
        if generation.stopped_at is not None and row["occurred"] >= generation.stopped_at:
            reason = (
                DenyReason.ENTITLEMENT_WITHDRAWN
                if generation.stop_change and self._is_withdraw(generation.stop_change)
                else DenyReason.CREDENTIAL_REPLACED
            )
            return self._deny_reserve(row, txn, reason)

        # 共同限额：检查的是清算方当前账上的可用份额（含其他网点在途预留）。
        if ledger.available < row["quantity"]:
            return self._deny_reserve(
                row,
                txn,
                DenyReason.INSUFFICIENT_SHARE,
                f"可用 {ledger.available}，申请 {row['quantity']}",
            )

        ledger.reserved += row["quantity"]
        txn.state = TxnState.OPEN
        self._snapshot(row["id"], row["received"], ledger)
        return EventDecision(
            row["id"], "reserve", row["transaction"], row["site"],
            row["occurred"], row["received"], Decision.ACCEPTED,
            detail=f"预留 {row['quantity']}，可用余额 {ledger.available}",
        )

    def _deny_reserve(
        self, row: dict, txn: TxnRecord, reason: DenyReason | str, detail: str = ""
    ) -> EventDecision:
        txn.state = TxnState.DENIED
        txn.deny_reason = getattr(reason, "value", reason)
        return self._deny(row, reason, detail)

    # ------------------------------------------------------------------ #
    # deliver：实际交货，只消耗收到的数量
    # ------------------------------------------------------------------ #
    def _handle_deliver(self, row: dict) -> EventDecision:
        txn = self.transactions.get(row["transaction"])
        if txn is None or txn.state == TxnState.DENIED:
            return self._deny(row, DenyReason.NO_OPEN_RESERVE)
        ledger = self.ledgers[txn.entitlement_id]

        if txn.state not in (TxnState.OPEN, TxnState.CLOSE_REQUESTED):
            return self._deny(row, "reserve_already_settled", "预留已结清，交货重复")
        if txn.site != row["site"]:
            return self._deny(row, DenyReason.NO_OPEN_RESERVE)

        # 停用前合规发生的实际交货仍可结算：预留受理在停用/撤项之前即可。
        if ledger.withdrawn_at is not None and not self._reserve_predates(txn, ledger):
            return self._deny(row, DenyReason.ENTITLEMENT_WITHDRAWN)
        if row["quantity"] > txn.reserve_qty:
            return self._deny(
                row,
                DenyReason.QUANTITY_EXCEEDS_RESERVE,
                f"交货 {row['quantity']} 超过预留 {txn.reserve_qty}",
            )

        ledger.reserved -= txn.reserve_qty
        ledger.settled_gross += row["quantity"]
        txn.delivered_qty = row["quantity"]
        txn.decided_quantity = row["quantity"]
        txn.state = TxnState.SETTLED
        txn.events.append(row["id"])
        self._snapshot(row["id"], row["received"], ledger)
        return EventDecision(
            row["id"], "deliver", row["transaction"], row["site"],
            row["occurred"], row["received"], Decision.ACCEPTED,
            detail=f"结算交货 {row['quantity']}，预留余量 {txn.reserve_qty - row['quantity']} 恢复",
        )

    # ------------------------------------------------------------------ #
    # not_delivered：柜台明确未交货，全额释放
    # ------------------------------------------------------------------ #
    def _handle_not_delivered(self, row: dict) -> EventDecision:
        txn = self.transactions.get(row["transaction"])
        if txn is None or txn.state == TxnState.DENIED:
            return self._deny(row, DenyReason.NO_OPEN_RESERVE)
        if txn.state not in (TxnState.OPEN, TxnState.CLOSE_REQUESTED):
            return self._deny(row, "reserve_already_settled", "预留已结清")
        ledger = self.ledgers[txn.entitlement_id]

        ledger.reserved -= txn.reserve_qty
        txn.state = TxnState.CLOSED_NOT_DELIVERED
        txn.events.append(row["id"])
        self._snapshot(row["id"], row["received"], ledger)
        return EventDecision(
            row["id"], "not_delivered", row["transaction"], row["site"],
            row["occurred"], row["received"], Decision.ACCEPTED,
            detail=f"确认未交货，释放预留 {txn.reserve_qty}",
        )

    # ------------------------------------------------------------------ #
    # close：撤销申请，不是未交货证明
    # ------------------------------------------------------------------ #
    def _handle_close(self, row: dict) -> EventDecision:
        txn = self.transactions.get(row["transaction"])
        if txn is None or txn.state == TxnState.DENIED:
            return self._deny(row, DenyReason.NO_OPEN_RESERVE)
        if txn.state in (TxnState.SETTLED, TxnState.CLOSED_NOT_DELIVERED):
            return self._deny(row, "reserve_already_settled", "预留已结清，撤销申请无效")
        if txn.state == TxnState.OPEN:
            txn.state = TxnState.CLOSE_REQUESTED
            txn.close_request_event = row["id"]
        txn.events.append(row["id"])
        # 关键：不调整 ledger.reserved，份额继续占用直到有明确结论。
        self._snapshot(row["id"], row["received"], self.ledgers[txn.entitlement_id])
        return EventDecision(
            row["id"], "close", row["transaction"], row["site"],
            row["occurred"], row["received"], Decision.ACCEPTED,
            detail="登记撤销申请；在未交货确认或交货数量到达前继续占用份额",
        )

    # ------------------------------------------------------------------ #
    # return：部分退货，只回调确曾结算的部分
    # ------------------------------------------------------------------ #
    def _handle_return(self, row: dict) -> EventDecision:
        txn = self.transactions.get(row["transaction"])
        if txn is None or txn.state != TxnState.SETTLED:
            return self._deny(row, DenyReason.NO_OPEN_RESERVE, "只能对已结算交易退货")
        if txn.site != row["site"]:
            return self._deny(row, DenyReason.NO_OPEN_RESERVE)
        if txn.returned_qty + row["quantity"] > txn.delivered_qty:
            return self._deny(
                row,
                DenyReason.RETURN_EXCEEDS_SETTLED,
                f"累计退货将超过实际交货 {txn.delivered_qty}",
            )
        ledger = self.ledgers[txn.entitlement_id]

        ledger.returned += row["quantity"]
        txn.returned_qty += row["quantity"]
        txn.decided_quantity = txn.delivered_qty - txn.returned_qty
        txn.events.append(row["id"])
        self._snapshot(row["id"], row["received"], ledger)
        return EventDecision(
            row["id"], "return", row["transaction"], row["site"],
            row["occurred"], row["received"], Decision.ACCEPTED,
            detail=(
                f"受理退货 {row['quantity']}，本交易净结算 {txn.decided_quantity}"
                + ("（资格已撤项，份额不重新放开）" if ledger.withdrawn_at is not None else "")
            ),
        )

    # ------------------------------------------------------------------ #
    # 辅助
    # ------------------------------------------------------------------ #
    def _active_term(
        self, site: str, season: str, product: str, moment: int
    ) -> Optional[MerchantTerm]:
        for term in self.terms:
            if (
                term.site == site
                and term.season == season
                and term.product == product
                and moment <= term.active_to
            ):
                return term
        return None

    def _is_withdraw(self, change_id: str) -> bool:
        return any(
            entry["change_id"] == change_id and entry["change"] == "withdraw_entitlement"
            for entry in self.change_log
        )

    @staticmethod
    def _reserve_predates(txn: TxnRecord, ledger: EntitlementLedger) -> bool:
        """预留是否在撤项生效之前已合规受理（比较预留的业务时刻）。"""
        if ledger.withdrawn_at is None:
            return True
        if txn.reserve_occurred is None:
            return False
        return txn.reserve_occurred < ledger.withdrawn_at

    def _deny(
        self, row: dict, reason: DenyReason | str, detail: str = ""
    ) -> EventDecision:
        return EventDecision(
            row["id"], row["kind"], row["transaction"], row["site"],
            row["occurred"], row["received"], Decision.DENIED,
            reason=getattr(reason, "value", reason), detail=detail,
        )

    def _snapshot(self, event_id: str, moment: int, ledger: EntitlementLedger) -> None:
        self.snapshots.append(
            Snapshot(
                at_event=event_id,
                received=moment,
                entitlement_id=ledger.id,
                reserved=ledger.reserved,
                settled_gross=ledger.settled_gross,
                returned=ledger.returned,
                available=ledger.available,
                withdrawn=ledger.withdrawn_at is not None,
            )
        )


def run_clearing(feeds: dict[str, list[dict]]) -> ClearingResult:
    """从已校验的 feeds 字典直接跑完整清算。"""
    from .ingestion import build_ledgers, build_presentations, build_terms

    engine = ClearingEngine(
        build_ledgers(feeds["entitlements"]),
        build_presentations(feeds["presentations"]),
        build_terms(feeds["merchant_terms"]),
    )
    return engine.run(feeds["counter_events"], feeds["credential_changes"])
