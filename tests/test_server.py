"""HTTP 路由层测试（不起 socket，直接调用 Application.handle）。"""

import unittest

from support import FEED_DIR

from redeem.server import build_application


class HttpRoutingTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = build_application(FEED_DIR)

    def test_health(self):
        status, payload = self.app.handle("GET", "/healthz")
        self.assertEqual(status, 200)
        self.assertEqual(payload["status"], "ok")

    def test_store_routing_and_scope(self):
        status, payload = self.app.handle(
            "GET", "/store/store-a?operator=p21"
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["site"], "store-a")

        status, payload = self.app.handle(
            "GET", "/store/store-b?operator=p21"
        )
        self.assertEqual(status, 403)

        status, payload = self.app.handle("GET", "/store/store-a")
        self.assertEqual(status, 401)

    def test_holder_routing(self):
        status, payload = self.app.handle("GET", "/holder/p65")
        self.assertEqual(status, 200)
        self.assertTrue(payload["balances"])

    def test_clearing_routing(self):
        status, payload = self.app.handle("GET", "/clearing/totals?staff=c1")
        self.assertEqual(status, 200)
        self.assertEqual(len(payload["entitlements"]), 4)

        status, payload = self.app.handle(
            "GET", "/clearing/dispute/t-2?staff=c1"
        )
        self.assertEqual(status, 200)
        self.assertEqual(payload["state"], "denied")

        status, payload = self.app.handle(
            "GET", "/clearing/dispute/t-999?staff=c1"
        )
        self.assertEqual(status, 404)

    def test_unknown_route_and_method(self):
        self.assertEqual(self.app.handle("GET", "/nope")[0], 404)
        self.assertEqual(self.app.handle("POST", "/healthz")[0], 405)


if __name__ == "__main__":
    unittest.main()
