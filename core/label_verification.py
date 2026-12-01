"""LAN barcode verification sessions for printed shipping labels."""
from __future__ import annotations

import hmac
import html
import json
import logging
import secrets
import ssl
import threading
import uuid
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Mapping
from urllib.parse import parse_qs, urlparse

from core.label_verification_certificates import (
    ensure_local_server_certificate,
    get_local_ipv4_addresses,
    get_preferred_local_ipv4,
)
from core.paths import get_data_path, get_project_root

logger = logging.getLogger(__name__)


def _text(value: Any) -> str:
    return str(value).strip() if value is not None else ""


def build_label_reference(package: Mapping[str, Any]) -> dict[str, Any] | None:
    """Create the small, private reference record needed to verify one package."""
    seller = package.get("_seller") or {}
    seller_id = _text(seller.get("id"))
    package_id = _text(package.get("shipmentPackageId"))
    order_number = _text(package.get("orderNumber"))
    tracking_barcode = _text(package.get("cargoTrackingNumber"))
    address = package.get("shipmentAddress") or {}
    customer_name = _text(address.get("fullName")) if isinstance(address, Mapping) else ""
    if not customer_name:
        customer_name = " ".join(
            name
            for name in (
                _text(package.get("customerFirstName")),
                _text(package.get("customerLastName")),
            )
            if name
        )
    identity = package_id or order_number or tracking_barcode
    if not identity:
        return None

    codes = list(
        dict.fromkeys(
            code for code in (tracking_barcode, order_number, package_id) if code
        )
    )
    return {
        "id": f"{seller_id}:{identity}" if seller_id else identity,
        "seller_id": seller_id,
        "customer_name": customer_name,
        "order_number": order_number,
        "package_id": package_id,
        "barcode": tracking_barcode,
        "barcode_aliases": codes,
    }


def build_label_references(
    packages: list[Mapping[str, Any]],
) -> list[dict[str, Any]]:
    references: dict[str, dict[str, Any]] = {}
    for package in packages:
        reference = build_label_reference(package)
        if reference is None:
            continue
        reference_id = reference["id"]
        if reference_id in references and references[reference_id] != reference:
            raise ValueError(
                f"Multiple packages share the verification ID {reference_id!r}."
            )
        references[reference_id] = reference
    return list(references.values())


class LabelVerificationSession:
    def __init__(
        self,
        references: list[Mapping[str, Any]],
        data_dir: str | Path | None = None,
        record_order_state: bool = False,
    ):
        self.session_id = uuid.uuid4().hex
        self.created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self._lock = threading.RLock()
        self._record_order_state = record_order_state
        self._references: dict[str, dict[str, Any]] = {}
        self._tracking_codes: dict[str, set[str]] = {}
        self._identifier_codes: dict[str, set[str]] = {}
        self._scan_counts: dict[str, int] = {}
        self._scan_events: list[dict[str, Any]] = []
        self._unexpected_count = 0
        self._unexpected_events: list[dict[str, Any]] = []
        self._data_path = (
            Path(data_dir) / f"verification_{self.session_id}.json"
            if data_dir is not None
            else None
        )

        for value in references:
            reference = dict(value)
            reference_id = _text(reference.get("id"))
            if not reference_id:
                raise ValueError("Each verification reference must have an ID.")
            if reference_id in self._references:
                raise ValueError(f"Duplicate verification reference ID: {reference_id}.")
            reference["id"] = reference_id
            reference["seller_id"] = _text(reference.get("seller_id"))
            reference["customer_name"] = _text(reference.get("customer_name"))
            reference["order_number"] = _text(reference.get("order_number"))
            reference["package_id"] = _text(reference.get("package_id"))
            reference["barcode"] = _text(reference.get("barcode"))
            aliases = list(
                dict.fromkeys(
                    code for code in (_text(v) for v in reference.get("barcode_aliases", []))
                    if code
                )
            )
            reference["barcode_aliases"] = aliases
            self._references[reference_id] = reference
            self._scan_counts[reference_id] = 0
            if reference["barcode"]:
                self._tracking_codes.setdefault(reference["barcode"], set()).add(
                    reference_id
                )
            for code in aliases:
                self._identifier_codes.setdefault(code, set()).add(reference_id)

        if not self._references:
            raise ValueError("Select at least one package with an order or package ID.")

    @property
    def data_path(self) -> Path | None:
        return self._data_path

    def persist(self) -> None:
        with self._lock:
            self._persist_snapshot(self._snapshot_unlocked())

    def scan(self, raw_code: str) -> dict[str, Any]:
        code = _text(raw_code)
        if not code:
            raise ValueError("The scanned barcode is empty.")

        with self._lock:
            matches = self._tracking_codes.get(code)
            if matches is None:
                matches = self._identifier_codes.get(code, set())
            now = datetime.now(timezone.utc).isoformat(timespec="seconds")

            if not matches:
                result = {
                    "status": "unexpected",
                    "code": code,
                    "message": "Barcode is not in this verification list.",
                    "reference": None,
                }
                self._unexpected_count += 1
                event = {**result, "timestamp": now}
                self._unexpected_events.append(event)
            elif len(matches) > 1:
                result = {
                    "status": "unexpected",
                    "code": code,
                    "message": "Barcode matches more than one selected package.",
                    "reference": None,
                }
                self._unexpected_count += 1
                event = {**result, "timestamp": now}
                self._unexpected_events.append(event)
            else:
                reference_id = next(iter(matches))
                previous_count = self._scan_counts[reference_id]
                self._scan_counts[reference_id] = previous_count + 1
                result = {
                    "status": "duplicate" if previous_count else "verified",
                    "code": code,
                    "message": (
                        "This package was already scanned."
                        if previous_count
                        else "Package verified."
                    ),
                    "reference": dict(self._references[reference_id]),
                }
                event = {**result, "timestamp": now}
                self._scan_events.append(event)

            try:
                if result["status"] == "verified" and self._record_order_state:
                    from core.order_state import mark_label_verified

                    mark_label_verified(result["reference"])
                snapshot = self._snapshot_unlocked()
                self._persist_snapshot(snapshot)
            except (OSError, RuntimeError):
                if result["status"] in ("unexpected",):
                    self._unexpected_count -= 1
                    self._unexpected_events.pop()
                else:
                    self._scan_counts[reference_id] = previous_count
                    self._scan_events.pop()
                raise

            return {**result, "state": snapshot}

    def snapshot(self) -> dict[str, Any]:
        with self._lock:
            return self._snapshot_unlocked()

    def _snapshot_unlocked(self) -> dict[str, Any]:
        expected = []
        for reference_id, reference in self._references.items():
            scan_count = self._scan_counts[reference_id]
            expected.append(
                {
                    **reference,
                    "status": "verified" if scan_count else "not_verified",
                    "scans": scan_count,
                }
            )
        verified_count = sum(count > 0 for count in self._scan_counts.values())
        duplicate_count = sum(max(count - 1, 0) for count in self._scan_counts.values())
        return {
            "session_id": self.session_id,
            "created_at": self.created_at,
            "expected": expected,
            "verified_count": verified_count,
            "not_verified_count": len(expected) - verified_count,
            "duplicate_count": duplicate_count,
            "unexpected_count": self._unexpected_count,
            "recent_scans": self._scan_events[-30:],
            "recent_unexpected": self._unexpected_events[-30:],
        }

    def _persist_snapshot(self, snapshot: dict[str, Any]) -> None:
        if self._data_path is None:
            return
        self._data_path.parent.mkdir(parents=True, exist_ok=True)
        temp_path = self._data_path.with_suffix(".json.tmp")
        try:
            temp_path.write_text(
                json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            temp_path.replace(self._data_path)
        except OSError:
            if temp_path.exists():
                temp_path.unlink()
            raise


class _VerificationHTTPServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        address: tuple[str, int],
        manager: "LabelVerificationServer",
        secure: bool,
    ):
        self.manager = manager
        self.secure = secure
        super().__init__(address, _VerificationRequestHandler)


class _VerificationRequestHandler(BaseHTTPRequestHandler):
    server: _VerificationHTTPServer

    def log_message(self, *_: Any) -> None:
        path = urlparse(self.path).path
        logger.info("Label verification request %s %s", self.client_address[0], path)

    def do_GET(self) -> None:
        manager = self.server.manager
        parsed = urlparse(self.path)
        route = parsed.path

        if route == "/cert/ca.crt" and not self.server.secure:
            cert_path = manager.ca_cert_path
            self._send_bytes(
                200,
                cert_path.read_bytes(),
                "application/x-x509-ca-cert",
                "attachment; filename=\"Luma-Label-Verification-CA.crt\"",
            )
            return

        if route == "/setup" and not self.server.secure:
            content = manager._setup_page()
            self._send_bytes(200, content, "text/html; charset=utf-8")
            return

        if not self.server.secure:
            self._send_json(404, {"error": "Not found."})
            return

        if route == "/api/state":
            if not self._authorized(parsed.query):
                self._send_json(401, {"error": "Verification session token required."})
                return
            self._send_json(200, manager.session.snapshot())
            return

        if route in ("/scan", "/static/scanner.js", "/static/zxing.min.js"):
            if not self._authorized(parsed.query, allow_query=True):
                self._send_json(401, {"error": "Verification session token required."})
                return
            content_type = "text/html; charset=utf-8"
            if route == "/scan":
                content = manager._scanner_page()
            else:
                content = manager._static_file(route.removeprefix("/static/"))
                content_type = (
                    "text/javascript; charset=utf-8"
                    if route.endswith(".js")
                    else "application/octet-stream"
                )
            self._send_bytes(200, content, content_type)
            return

        self._send_json(404, {"error": "Not found."})

    def do_POST(self) -> None:
        if not self.server.secure or urlparse(self.path).path != "/api/scan":
            self._send_json(404, {"error": "Not found."})
            return
        if not self._authorized(""):
            self._send_json(401, {"error": "Verification session token required."})
            return

        try:
            content_length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_json(400, {"error": "Invalid request length."})
            return
        if content_length < 1 or content_length > 2048:
            self._send_json(413, {"error": "Scan request is empty or too large."})
            return
        try:
            payload = json.loads(self.rfile.read(content_length))
        except (json.JSONDecodeError, UnicodeDecodeError):
            self._send_json(400, {"error": "Invalid JSON scan request."})
            return
        if not isinstance(payload, dict) or not isinstance(payload.get("code"), str):
            self._send_json(400, {"error": "A barcode string is required."})
            return
        try:
            result = self.server.manager.session.scan(payload["code"])
        except ValueError as exc:
            self._send_json(400, {"error": str(exc)})
            return
        except OSError as exc:
            logger.exception("Could not save label verification scan.")
            self._send_json(500, {"error": f"Could not save scan result: {exc}"})
            return
        except RuntimeError as exc:
            logger.exception("Could not update order-processing state after a label scan.")
            self._send_json(500, {"error": f"Could not update order state: {exc}"})
            return
        self._send_json(200, result)

    def _authorized(self, query: str, allow_query: bool = False) -> bool:
        supplied = ""
        if allow_query:
            supplied = parse_qs(query).get("token", [""])[0]
        if not supplied:
            authorization = self.headers.get("Authorization", "")
            if authorization.startswith("Bearer "):
                supplied = authorization[7:]
        return hmac.compare_digest(supplied, self.server.manager.token)

    def _send_json(self, status_code: int, payload: dict[str, Any]) -> None:
        self._send_bytes(
            status_code,
            json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            "application/json; charset=utf-8",
        )

    def _send_bytes(
        self,
        status_code: int,
        content: bytes,
        content_type: str,
        disposition: str | None = None,
    ) -> None:
        self.send_response(status_code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
            "img-src 'self' data:; connect-src 'self'; media-src 'self' blob:",
        )
        if disposition:
            self.send_header("Content-Disposition", disposition)
        self.end_headers()
        self.wfile.write(content)


class LabelVerificationServer:
    def __init__(
        self,
        references: list[Mapping[str, Any]],
        data_dir: str | Path | None = None,
    ):
        self.data_dir = (
            Path(data_dir)
            if data_dir
            else get_data_path("data") / "label_verification"
        )
        self.session = LabelVerificationSession(
            references,
            self.data_dir,
            record_order_state=True,
        )
        self.token = secrets.token_urlsafe(32)
        self.ca_cert_path: Path | None = None
        self._https_server: _VerificationHTTPServer | None = None
        self._http_server: _VerificationHTTPServer | None = None
        self._threads: list[threading.Thread] = []
        self._addresses: dict[str, str] = {}

    @property
    def is_running(self) -> bool:
        return self._https_server is not None

    @property
    def addresses(self) -> dict[str, str]:
        if not self.is_running:
            return {}
        return dict(self._addresses)

    def start(self) -> dict[str, str]:
        if self.is_running:
            raise RuntimeError("The label verification server is already running.")

        local_ips = get_local_ipv4_addresses()
        preferred_ip = get_preferred_local_ipv4(local_ips)
        self.ca_cert_path, cert_path, key_path = ensure_local_server_certificate(
            self.data_dir / "certs"
        )
        tls_context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls_context.load_cert_chain(str(cert_path), str(key_path))

        https_server = _VerificationHTTPServer(("0.0.0.0", 0), self, secure=True)
        http_server: _VerificationHTTPServer | None = None
        started_servers: list[_VerificationHTTPServer] = []
        try:
            http_server = _VerificationHTTPServer(("0.0.0.0", 0), self, secure=False)
            https_server.socket = tls_context.wrap_socket(
                https_server.socket, server_side=True
            )
            self.session.persist()
            self._https_server = https_server
            self._http_server = http_server
            self._addresses = {
                "scanner_url": (
                    f"https://{preferred_ip}:{https_server.server_address[1]}"
                    f"/scan?token={self.token}"
                ),
                "setup_url": (
                    f"http://{preferred_ip}:{http_server.server_address[1]}/setup"
                ),
                "ca_download_url": (
                    f"http://{preferred_ip}:{http_server.server_address[1]}/cert/ca.crt"
                ),
                "local_ips": ", ".join(local_ips),
            }
            for server, label in (
                (https_server, "Luma-label-verification-HTTPS"),
                (http_server, "Luma-label-verification-setup"),
            ):
                thread = threading.Thread(
                    target=server.serve_forever,
                    name=label,
                    daemon=True,
                )
                thread.start()
                self._threads.append(thread)
                started_servers.append(server)
        except Exception:
            for server in started_servers:
                server.shutdown()
            https_server.server_close()
            if http_server is not None:
                http_server.server_close()
            for thread in self._threads:
                thread.join(timeout=3)
            self._https_server = None
            self._http_server = None
            self._threads.clear()
            raise
        return self.addresses

    def stop(self) -> None:
        servers = [
            server
            for server in (self._https_server, self._http_server)
            if server is not None
        ]
        if not servers:
            return
        for server in servers:
            server.shutdown()
        for server in servers:
            server.server_close()
        for thread in self._threads:
            thread.join(timeout=3)
            if thread.is_alive():
                raise RuntimeError(f"Could not stop server thread {thread.name}.")
        self._https_server = None
        self._http_server = None
        self._threads.clear()
        self._addresses.clear()

    def _web_file(self, name: str) -> Path:
        return get_project_root() / "label_verification" / "web" / name

    def _static_file(self, name: str) -> bytes:
        if name not in ("scanner.js", "zxing.min.js"):
            raise FileNotFoundError(name)
        return self._web_file(name).read_bytes()

    def _scanner_page(self) -> bytes:
        content = self._web_file("scan.html").read_text(encoding="utf-8")
        token = html.escape(self.token, quote=True)
        content = content.replace("__TOKEN__", token)
        return content.encode("utf-8")

    def _setup_page(self) -> bytes:
        if self.ca_cert_path is None:
            raise RuntimeError("The verification certificate has not been initialized.")
        content = self._web_file("setup.html").read_text(encoding="utf-8")
        content = content.replace("__CA_URL__", html.escape("/cert/ca.crt", quote=True))
        return content.encode("utf-8")
