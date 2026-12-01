"""Guard the V1 paper-only API and backend boundary."""

import ast
import re
from pathlib import Path

from fastapi import routing

from api.app import create_app

ROOT = Path(__file__).resolve().parents[1]
TRADING_SDKS = {"xtquant", "qmt", "citic_qmt", "citic_trading"}
LIVE_CREDENTIAL = re.compile(
    r"(?:BROKER_(?:ORDER_)?|LIVE_(?:TRADING_|BROKER_|ORDER_)|QMT_|XTQUANT_|CITIC_(?:TRADE_|ORDER_))"
    r"(?:KEY|API_KEY|TOKEN|SECRET|PASSWORD|CREDENTIALS?)"
)
LIVE_API_WORDS = {"live", "real-trading", "broker-orders", "submit-live", "cancel-live", "place-order"}
BROKER_ORDER_METHODS = {"submit_order", "cancel_order", "get_order"}


def _route_paths(routes, prefix=""):
    # FastAPI versions with lazy router inclusion need effective paths, including hidden routes.
    iter_contexts = getattr(routing, "iter_route_contexts", iter)
    for route in iter_contexts(routes):
        path = prefix + (getattr(route, "path", None) or "")
        children = getattr(route, "routes", ())
        if children:
            yield from _route_paths(children, path)
        if path and (getattr(route, "methods", None) or getattr(route, "endpoint", None)):
            yield path


def test_api_has_no_live_order_routes(tmp_path):
    app = create_app(static_dir=tmp_path / "empty-static")
    paths = set(_route_paths(app.routes))
    assert "/api/v1/paper/accounts" in paths
    forbidden = []
    for path in paths:
        parts = path.strip("/").lower().replace("_", "-").split("/")
        if LIVE_API_WORDS.intersection(parts):
            forbidden.append(path)
        elif parts[:3] != ["api", "v1", "paper"] and {"order", "orders"}.intersection(parts):
            forbidden.append(path)
    assert not forbidden, sorted(forbidden)


def test_backend_has_no_live_execution_adapter_sdk_or_order_credentials():
    sources = [ROOT / name for name in ("main.py", "server.py", "webui.py")]
    for directory in ("src", "api", "data_provider", "bot"):
        sources.extend((ROOT / directory).rglob("*.py"))

    forbidden = []
    for path in sources:
        nodes = tuple(ast.walk(ast.parse(path.read_bytes(), filename=str(path))))
        port_names = {"ExecutionBroker"}
        for node in nodes:
            if isinstance(node, ast.ImportFrom):
                port_names.update(
                    alias.asname or alias.name for alias in node.names if alias.name == "ExecutionBroker"
                )
            if isinstance(node, (ast.Import, ast.ImportFrom)):
                modules = [alias.name for alias in node.names] if isinstance(node, ast.Import) else [node.module or ""]
                if any(module.split(".")[0] in TRADING_SDKS for module in modules):
                    forbidden.append((path.relative_to(ROOT), node.lineno, "trading SDK import"))
            if isinstance(node, ast.Constant) and isinstance(node.value, str) and LIVE_CREDENTIAL.fullmatch(node.value):
                forbidden.append((path.relative_to(ROOT), node.lineno, "order credential setting"))
        for node in nodes:
            if not isinstance(node, ast.ClassDef):
                continue
            extends_broker_port = any(
                (isinstance(base, ast.Name) and base.id in port_names)
                or (isinstance(base, ast.Attribute) and base.attr == "ExecutionBroker")
                for base in node.bases
            )
            methods = {
                member.name for member in node.body
                if isinstance(member, (ast.FunctionDef, ast.AsyncFunctionDef))
            }
            is_port = path == ROOT / "src" / "trading" / "ports.py" and node.name == "ExecutionBroker"
            if extends_broker_port or (BROKER_ORDER_METHODS <= methods and not is_port):
                forbidden.append((path.relative_to(ROOT), node.lineno, "execution broker adapter"))

    for line in (ROOT / ".env.example").read_text(encoding="utf-8").splitlines():
        key = line.lstrip("# ").partition("=")[0].strip()
        if LIVE_CREDENTIAL.fullmatch(key):
            forbidden.append((Path(".env.example"), key, "order credential setting"))
    assert not forbidden, forbidden
