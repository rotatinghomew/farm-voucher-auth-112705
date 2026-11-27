"""隐私边界与访问控制测试：柜台、持证人、清算三个入口互不可越界。"""

import json
import unittest

from support import load_fixture_feeds

from redeem import run_clearing, AccessDenied, Principal
from redeem.views import AccessController, full_drill_report


class ViewTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.result = run_clearing(load_fixture_feeds())
        self.controller = AccessController(self.result)

    def dump(self, payload) -> str:
        return json.dumps(payload, ensure_ascii=False)


class StoreViewTest(ViewTestBase):
    def test_store_sees_only_own_local_refs_and_results(self):
        view = self.controller.store_view(Principal.store("p21"), "store-a")
        refs = {p["local_ref"] for p in view["presentations"]}
        self.assertEqual(refs, {"a-local1", "a-local2", "a-local3"})
        txn_ids = {t["transaction"] for t in view["transactions"]}
        # store-a 能看到本站被拒/受理/结算的交易，但看不到 store-b 的 t-2/t-3。
        self.assertEqual(txn_ids, {"t-1", "t-4"})
        t1 = next(t for t in view["transactions"] if t["transaction"] == "t-1")
        self.assertEqual(t1["settled_quantity"], 45)
        self.assertTrue(t1["close_request_pending"] is False)

    def test_store_view_never_leaks_identity_or_clearing_refs(self):
        for site, operator in (("store-a", "p21"), ("store-b", "p27")):
            view = self.controller.store_view(Principal.store(operator), site)
            text = self.dump(view)
            for secret in ("p65", "p71", "e-1", "e-2", "e-3", "vc-11", "vc-14"):
                self.assertNotIn(secret, text, f"{site} 视图泄漏了 {secret}")

    def test_store_b_cannot_correlate_store_a_transactions(self):
        view = self.controller.store_view(Principal.store("p27"), "store-b")
        text = self.dump(view)
        # 邻站的交易编号、本地引用一律不出现。
        for secret in ("t-1", "t-4", "a-local1", "a-local2"):
            self.assertNotIn(secret, text)
        # 本站被共同限额拒绝的预留可见，且带拒绝原因。
        t2 = next(t for t in view["transactions"] if t["transaction"] == "t-2")
        self.assertEqual(t2["state"], "denied")
        self.assertIsNotNone(t2["deny_reason"])

    def test_operator_not_assigned_to_site_is_denied(self):
        with self.assertRaises(AccessDenied):
            self.controller.store_view(Principal.store("p21"), "store-b")
        with self.assertRaises(AccessDenied):
            self.controller.store_view(Principal.holder("p65"), "store-a")

    def test_newly_arrived_holder_is_visible_to_store(self):
        # 项目受理后才来的领用者（ps-5 只有持证证明、尚无柜台事件）
        # 仍出现在本站持有证明清单中。
        view = self.controller.store_view(Principal.store("p21"), "store-a")
        ps5 = next(p for p in view["presentations"] if p["proof"] == "ps-5")
        self.assertEqual(ps5["local_ref"], "a-local3")


class HolderViewTest(ViewTestBase):
    def test_holder_sees_per_product_balances(self):
        view = self.controller.holder_view(Principal.holder("p65"), "p65")
        by_product = {(b["season"], b["product"]): b for b in view["balances"]}
        urea = by_product[("rain-27", "urea")]
        dap = by_product[("rain-27", "dap")]
        self.assertEqual(urea["available"], 55)
        self.assertEqual(urea["settled_net"], 45)
        self.assertEqual(dap["available"], 0)
        self.assertTrue(dap["withdrawn"])
        # 分品类额度不合并：dry-28 的 90 与 rain-27 各自独立。
        self.assertEqual(by_product[("dry-28", "urea")]["available"], 90)

    def test_holder_view_has_no_store_or_counter_traces(self):
        view = self.controller.holder_view(Principal.holder("p65"), "p65")
        text = self.dump(view)
        for secret in ("store-a", "store-b", "local", "t-1", "p21", "p27"):
            self.assertNotIn(secret, text)

    def test_holder_cannot_query_another_person(self):
        # 入口按路径上的 owner 授权：身份与查询对象不一致即拒绝。
        with self.assertRaises(AccessDenied):
            self.controller.holder_view(Principal.holder("p65"), "p71")
        # 非持证人身份不能使用持证人入口。
        with self.assertRaises(AccessDenied):
            self.controller.holder_view(Principal.store("p65"), "p65")

    def test_other_holder_is_isolated(self):
        view = self.controller.holder_view(Principal.holder("p71"), "p71")
        self.assertEqual([b["entitlement"] for b in view["balances"]], ["e-3"])
        self.assertNotIn("e-1", self.dump(view))


class ClearingViewTest(ViewTestBase):
    def test_dispute_by_business_no_shows_trail_without_identity(self):
        view = self.controller.dispute_view(Principal.clearing(), "t-1")
        self.assertEqual(view["state"], "settled")
        kinds = [e["kind"] for e in view["event_trail"]]
        # 交错到达：撤销申请登记在先，交货结清在后。
        self.assertEqual(kinds, ["reserve", "close", "deliver", "return"])
        text = self.dump(view)
        for secret in ("p65", "p71", "a-local1", "b-local4"):
            self.assertNotIn(secret, text)

    def test_dispute_unknown_business_no(self):
        with self.assertRaises(KeyError):
            self.controller.dispute_view(Principal.clearing(), "t-999")

    def test_totals_enforce_shared_ceiling_without_owner(self):
        view = self.controller.totals_view(Principal.clearing())
        text = self.dump(view)
        self.assertNotIn("p65", text)
        self.assertNotIn("p71", text)
        e1 = next(e for e in view["entitlements"] if e["entitlement_id"] == "e-1")
        self.assertEqual(e1["ceiling"], 100)
        self.assertEqual(e1["settled_net"], 45)
        self.assertEqual(e1["available"], 55)
        e2 = next(e for e in view["entitlements"] if e["entitlement_id"] == "e-2")
        self.assertTrue(e2["withdrawn"])
        self.assertEqual(e2["available"], 0)

    def test_non_clearing_principal_cannot_use_clearing_views(self):
        with self.assertRaises(AccessDenied):
            self.controller.totals_view(Principal.store("p21"))
        with self.assertRaises(AccessDenied):
            self.controller.dispute_view(Principal.holder("p65"), "t-1")
    def test_audit_trail_has_no_owner_fields(self):
        text = self.dump(self.controller.audit_decisions(Principal.clearing()))
        self.assertNotIn("p65", text)
        self.assertNotIn("p71", text)


class FullReportTest(ViewTestBase):
    def test_local_report_keeps_registry_side_identity_for_drill_only(self):
        report = full_drill_report(self.result)
        owners = {row["owner"] for row in report["ledgers"]}
        self.assertEqual(owners, {"p65", "p71"})


if __name__ == "__main__":
    unittest.main()
