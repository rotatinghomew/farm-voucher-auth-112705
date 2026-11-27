"""仅绑定回环地址的本地 HTTP 服务，提供分角色查询接口。

接口（全部返回 JSON）：

* ``GET /healthz``
* ``GET /store/<site>?operator=<已核实身份引用>``
* ``GET /holder/<owner>``
* ``GET /clearing/totals?staff=<工号>``
* ``GET /clearing/audit?staff=<工号>``
* ``GET /clearing/dispute/<business_no>?staff=<工号>``

启动：``python3 -m redeem.server --feeds feeds --port 8770``
身份只做本地演练用的简单校验；越权访问返回 403，跨范围查不到的编号返回 404。
"""

from __future__ import annotations

import argparse
import json
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from .engine import run_clearing
from .ingestion import load_feeds
from .views import AccessController, AccessDenied, Principal


class Application:
    """纯路由层，方便不绑定 socket 做单元测试。"""

    def __init__(self, controller: AccessController) -> None:
        self.controller = controller

    def handle(self, method: str, target: str) -> tuple[int, dict | list]:
        if method != "GET":
            return 405, {"error": "method_not_allowed"}
        parts = urlsplit(target)
        path = [segment for segment in parts.path.split("/") if segment]
        query = {key: values[0] for key, values in parse_qs(parts.query).items()}

        if path == ["healthz"]:
            return 200, {"status": "ok"}
        if len(path) == 2 and path[0] == "store":
            operator = query.get("operator", "")
            if not operator:
                return 401, {"error": "missing_operator"}
            try:
                return 200, self.controller.store_view(
                    Principal.store(operator), path[1]
                )
            except AccessDenied as exc:
                return 403, {"error": "access_denied", "detail": str(exc)}
        if len(path) == 2 and path[0] == "holder":
            try:
                return 200, self.controller.holder_view(
                    Principal.holder(path[1]), path[1]
                )
            except AccessDenied as exc:
                return 403, {"error": "access_denied", "detail": str(exc)}
        if path == ["clearing", "totals"]:
            try:
                return 200, self.controller.totals_view(
                    Principal.clearing(query.get("staff", "clerk-1"))
                )
            except AccessDenied as exc:
                return 403, {"error": "access_denied", "detail": str(exc)}
        if path == ["clearing", "audit"]:
            try:
                return 200, {"decisions": self.controller.audit_decisions(
                    Principal.clearing(query.get("staff", "clerk-1"))
                )}
            except AccessDenied as exc:
                return 403, {"error": "access_denied", "detail": str(exc)}
        if len(path) == 3 and path[:2] == ["clearing", "dispute"]:
            try:
                return 200, self.controller.dispute_view(
                    Principal.clearing(query.get("staff", "clerk-1")), path[2]
                )
            except AccessDenied as exc:
                return 403, {"error": "access_denied", "detail": str(exc)}
            except KeyError as exc:
                return 404, {"error": "unknown_business_no", "detail": str(exc)}
        return 404, {"error": "not_found"}


def build_application(feed_dir: str | Path) -> Application:
    feeds = load_feeds(feed_dir)
    result = run_clearing(feeds)
    return Application(AccessController(result))


def make_handler(app: Application) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        server_version = "LocalRedeem/1.0"

        def do_GET(self) -> None:  # noqa: N802 - stdlib 命名
            status, payload = app.handle("GET", self.path)
            body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt: str, *args) -> None:  # 保持本地输出简洁
            print(f"[redeem] {self.address_string()} {fmt % args}")

    return Handler


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="本地核销 HTTP 服务（仅回环）")
    parser.add_argument("--feeds", default="feeds")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8770)
    args = parser.parse_args(argv)

    app = build_application(args.feeds)
    httpd = ThreadingHTTPServer((args.host, args.port), make_handler(app))
    print(f"核销服务已启动: http://{args.host}:{args.port} (Ctrl+C 停止)")
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
