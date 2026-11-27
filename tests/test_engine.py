"""核销引擎规则测试：共同限额、预留生命周期、凭据停用与退货边界。"""

import unittest

# 先导入 support：它会把仓库根目录加入 sys.path，兼容 python3 -I 隔离模式。
from support import add_event, clone, find, load_fixture_feeds, remove

from redeem import DenyReason, TxnState, run_clearing
from redeem.ingestion import build_ledgers, build_presentations, build_terms
from redeem.engine import ClearingEngine


class FixtureScenarioTest(unittest.TestCase):
    """用仓库自带 feeds 验证完整演练链路。"""

    def setUp(self) -> None:
        self.feeds = load_fixture_feeds()
        self.result = run_clearing(self.feeds)

    def ledger(self, entitlement_id: str):
        return self.result.ledgers[entitlement_id]

    def txn(self, transaction: str):
        return self.result.transactions[transaction]

    def decision(self, event_id: str):
        return find([
            {"id": d.event_id, "decision": d.decision.value, "reason": d.reason}
            for d in self.result.decisions
        ], id=event_id)

    # 共同限额：两个网点不能把同一份余额连用两次 ----------------------- #
    def test_concurrent_reserves_share_one_ceiling(self):
        # t-1 先在 store-a 预留 75，只剩 25；t-2 在 store-b 申请 60 必须被拒。
        self.assertEqual(self.decision("ev-1")["decision"], "accepted")
        self.assertEqual(self.decision("ev-2")["decision"], "denied")
        self.assertEqual(
            self.decision("ev-2")["reason"], DenyReason.INSUFFICIENT_SHARE.value
        )
        self.assertEqual(self.txn("t-2").state, TxnState.DENIED)
        # 被拒预留不占用任何份额。
        self.assertEqual(self.ledger("e-1").reserved, 0)

    def test_deliver_consumes_only_received_quantity_and_restores_rest(self):
        # 预留 75，实际交货 55：只结算 55，20 在交货确认后恢复可用。
        t1 = self.txn("t-1")
        self.assertEqual(t1.state, TxnState.SETTLED)
        self.assertEqual(t1.delivered_qty, 55)
        self.assertEqual(t1.reserve_qty, 75)
        e1 = self.ledger("e-1")
        self.assertEqual(e1.settled_gross, 55)
        self.assertEqual(e1.reserved, 0)
        # ceiling 100 - 净结算 45 = 55 可用（退货 10 已回补）。
        self.assertEqual(e1.available, 55)

    def test_close_request_does_not_release_reserve(self):
        # 事件顺序：ev-4 close（occurred 30, received 37）先于 ev-3 deliver
        # （received 45）到达。撤销申请本身不是未交货证明，预留继续占用。
        close_decision = self.decision("ev-4")
        self.assertEqual(close_decision["decision"], "accepted")
        # 在收到交货之前的快照里，e-1 仍被预留 75 占用。
        snapshot_at_close = find(
            [s.__dict__ for s in self.result.snapshots], at_event="ev-4"
        )
        self.assertEqual(snapshot_at_close["reserved"], 75)
        # 交错到达的交货最终结清原预留。
        self.assertEqual(self.txn("t-1").state, TxnState.SETTLED)

    def test_not_delivered_releases_only_genuine_reserve(self):
        # t-2 的预留从未受理，后续 not_delivered 不能凭空释放份额。
        self.assertEqual(self.decision("ev-8")["decision"], "denied")
        self.assertEqual(self.decision("ev-8")["reason"], DenyReason.NO_OPEN_RESERVE.value)

    def test_lost_and_replaced_keeps_one_balance_and_stops_old_credential(self):
        e1 = self.ledger("e-1")
        self.assertEqual(len(e1.generations), 2)
        old = e1.generations["vc-11"]
        new = e1.generations["vc-14"]
        self.assertEqual(old.stopped_at, 31)
        self.assertIsNone(new.stopped_at)
        # 新凭据的预留指向同一资格同一份额账；因在途预留占着 75，超额被拒。
        t3 = self.txn("t-3")
        self.assertEqual(t3.state, TxnState.DENIED)
        self.assertEqual(t3.entitlement_id, "e-1")
        self.assertEqual(
            self.decision("ev-5")["reason"], DenyReason.INSUFFICIENT_SHARE.value
        )

    def test_product_ledgers_are_never_pooled(self):
        # p65 的 urea(e-1) 与 dap(e-2) 各自独立，dap 预留 30 不看 urea 的余额。
        self.assertEqual(self.txn("t-4").state, TxnState.SETTLED)
        e1 = self.ledger("e-1")
        e2 = self.ledger("e-2")
        self.assertNotEqual(e1.product, e2.product)
        self.assertEqual(e2.ceiling, 40)
        self.assertEqual(e1.settled_gross, 55)

    def test_withdraw_blocks_new_reserve_but_honors_prior_delivery(self):
        e2 = self.ledger("e-2")
        # cc-2 在 39 被知悉、36 生效；ev-9 交货 occurred 36，预留 ev-6 occurred 35
        # 发生在停用之前，合规交货仍可结算。
        self.assertEqual(self.decision("ev-9")["decision"], "accepted")
        self.assertEqual(e2.settled_gross, 20)
        self.assertIsNotNone(e2.withdrawn_at)
        self.assertEqual(e2.available, 0)

    def test_return_only_adjusts_settled_share_of_same_entitlement(self):
        e1, e2 = self.ledger("e-1"), self.ledger("e-2")
        e1_before, e2_net_before = e1.settled_gross, e2.net_settled
        self.assertEqual(self.decision("ev-7")["decision"], "accepted")
        self.assertEqual(self.decision("ev-10")["decision"], "accepted")
        # 退货只动本资格的已结算部分：e-2 退货 8 后净结算 12，可用仍为 0。
        self.assertEqual(e2.returned, 8)
        self.assertEqual(e2.net_settled, 12)
        self.assertEqual(e2.available, 0)
        # e-1 的总交货量不被其他资格的退货影响。
        self.assertEqual(e1.settled_gross, e1_before)
        self.assertGreaterEqual(e2_net_before, 12)

    def test_untouched_ledgers_keep_full_ceiling(self):
        self.assertEqual(self.ledger("e-3").available, 70)
        self.assertEqual(self.ledger("e-4").available, 90)


class CustomScenarioTest(unittest.TestCase):
    """改写合成资料，覆盖固定资料里没直接出现的规则分支。"""

    def _run(self, feeds):
        return ClearingEngine(
            build_ledgers(feeds["entitlements"]),
            build_presentations(feeds["presentations"]),
            build_terms(feeds["merchant_terms"]),
        ).run(feeds["counter_events"], feeds["credential_changes"])

    def test_old_credential_cannot_reserve_after_replacement(self):
        feeds = clone(load_fixture_feeds())
        # 移除在途的 t-1 预留与后续事件，让余额空出。
        for event_id in ("ev-1", "ev-2", "ev-3", "ev-4", "ev-5",
                         "ev-7", "ev-8"):
            remove(feeds["counter_events"], id=event_id)
        # 用旧凭据 vc-11 在补发生效（31）之后申请预留。
        add_event(feeds, "ev-x1", "t-1", "reserve", 10, occurred=33, received=40)
        result = self._run(feeds)
        self.assertEqual(result.transactions["t-1"].state, TxnState.DENIED)
        self.assertEqual(
            result.transactions["t-1"].deny_reason,
            DenyReason.CREDENTIAL_REPLACED.value,
        )
        self.assertEqual(result.ledgers["e-1"].reserved, 0)

    def test_inflight_reserve_survives_replacement_and_still_settles(self):
        feeds = clone(load_fixture_feeds())
        # 只保留 t-1 的预留 + 晚到交货，补发在两者之间生效。
        for event_id in ("ev-2", "ev-4", "ev-5", "ev-6", "ev-7",
                         "ev-8", "ev-9", "ev-10"):
            remove(feeds["counter_events"], id=event_id)
        result = self._run(feeds)
        e1 = result.ledgers["e-1"]
        # 去向未明的在途预留不因为补发而释放。
        self.assertIsNotNone(e1.generations["vc-11"].stopped_at)
        self.assertEqual(result.transactions["t-1"].state, TxnState.SETTLED)
        self.assertEqual(e1.settled_gross, 55)

    def test_withdrawn_entitlement_rejects_later_reserve(self):
        feeds = clone(load_fixture_feeds())
        remove(feeds["counter_events"], id="ev-6")
        # ev-6 原本 occurred 35；改到撤项生效（36）之后。
        add_event(feeds, "ev-6b", "t-4", "reserve", 30, occurred=40, received=41)
        result = self._run(feeds)
        self.assertEqual(result.transactions["t-4"].state, TxnState.DENIED)
        self.assertEqual(
            result.transactions["t-4"].deny_reason,
            DenyReason.ENTITLEMENT_WITHDRAWN.value,
        )

    def test_delivery_after_withdraw_without_prior_reserve_rejected(self):
        feeds = clone(load_fixture_feeds())
        # 撤项后才出现的预留+交货，没有停用前的合规预留。
        remove(feeds["counter_events"], id="ev-6")
        add_event(feeds, "ev-r", "t-4", "reserve", 30, occurred=40, received=41)
        add_event(feeds, "ev-d", "t-4", "deliver", 20, occurred=42, received=43)
        result = self._run(feeds)
        decisions = {d.event_id: d for d in result.decisions}
        self.assertEqual(decisions["ev-r"].decision.value, "denied")
        self.assertEqual(decisions["ev-d"].decision.value, "denied")
        self.assertEqual(decisions["ev-d"].reason, DenyReason.NO_OPEN_RESERVE.value)
        self.assertEqual(result.ledgers["e-2"].settled_gross, 0)

    def test_no_active_merchant_term_denies_reserve(self):
        feeds = clone(load_fixture_feeds())
        remove(feeds["counter_events"], id="ev-1")
        add_event(feeds, "ev-late", "t-1", "reserve", 10, occurred=70, received=70)
        result = self._run(feeds)
        self.assertEqual(
            result.transactions["t-1"].deny_reason, DenyReason.NO_TERM.value
        )

    def test_delivery_cannot_exceed_reserved_quantity(self):
        feeds = clone(load_fixture_feeds())
        remove(feeds["counter_events"], id="ev-3")
        add_event(feeds, "ev-3b", "t-1", "deliver", 80, occurred=29, received=45)
        result = self._run(feeds)
        decision = next(d for d in result.decisions if d.event_id == "ev-3b")
        self.assertEqual(decision.decision.value, "denied")
        self.assertEqual(
            decision.reason, DenyReason.QUANTITY_EXCEEDS_RESERVE.value
        )
        # 超额交货不结算，份额维持原状等待最终结论。
        self.assertEqual(result.ledgers["e-1"].settled_gross, 0)

    def test_return_cannot_exceed_delivered_quantity(self):
        feeds = clone(load_fixture_feeds())
        remove(feeds["counter_events"], id="ev-7")
        # t-1 实际交货 55，退货 60 必须被拒，且 e-1 净额不被改坏。
        add_event(feeds, "ev-7b", "t-1", "return", 60, occurred=50, received=51)
        result = self._run(feeds)
        decision = next(d for d in result.decisions if d.event_id == "ev-7b")
        self.assertEqual(decision.decision.value, "denied")
        self.assertEqual(decision.reason, DenyReason.RETURN_EXCEEDS_SETTLED.value)
        self.assertEqual(result.ledgers["e-1"].returned, 0)

    def test_close_then_not_delivered_settles_and_releases(self):
        feeds = clone(load_fixture_feeds())
        for event_id in ("ev-3", "ev-7"):
            remove(feeds["counter_events"], id=event_id)
        add_event(feeds, "ev-nd", "t-1", "not_delivered", 0, occurred=41, received=42)
        result = self._run(feeds)
        t1 = result.transactions["t-1"]
        self.assertEqual(t1.state, TxnState.CLOSED_NOT_DELIVERED)
        self.assertEqual(result.ledgers["e-1"].reserved, 0)
        self.assertEqual(result.ledgers["e-1"].settled_gross, 0)

    def test_second_reserve_fits_after_first_settlement(self):
        # 交货确认后余量恢复，后续同资格预留可以在剩余额度内成功。
        feeds = clone(load_fixture_feeds())
        remove(feeds["counter_events"], id="ev-5")
        # t-1 净结算 45 后，e-1 可用 55；用新凭据申请 40 应成功。
        add_event(feeds, "ev-5b", "t-3", "reserve", 40, occurred=55, received=56)
        result = self._run(feeds)
        self.assertEqual(result.transactions["t-3"].state, TxnState.OPEN)
        self.assertEqual(result.ledgers["e-1"].reserved, 40)
        self.assertEqual(result.ledgers["e-1"].available, 15)


if __name__ == "__main__":
    unittest.main()
