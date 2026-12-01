"""Durable order-processing state shared by the watcher, UI, and scanner."""
from __future__ import annotations

import copy
import json
import os
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from core.paths import get_data_path

try:
    TR_TZ = ZoneInfo("Europe/Istanbul")
except ZoneInfoNotFoundError:
    TR_TZ = timezone(timedelta(hours=3), "Europe/Istanbul")
STATE_FILENAME = "printed_packages.json"


def local_now(now: datetime | None = None) -> datetime:
    current = now or datetime.now(TR_TZ)
    if current.tzinfo is None:
        return current.replace(tzinfo=TR_TZ)
    return current.astimezone(TR_TZ)


def timestamp(now: datetime | None = None) -> str:
    return local_now(now).isoformat(timespec="milliseconds")


def empty_state() -> dict[str, Any]:
    return {"packages": {}, "sellers_seen": [], "in_progress": {}, "events": []}


def package_identity(package: Mapping[str, Any]) -> str:
    value = package.get("shipmentPackageId")
    if value is None or not str(value).strip():
        raise ValueError("A Trendyol shipmentPackageId is required to track an order.")
    return str(value).strip()


def _legacy_status(meta: Mapping[str, Any]) -> str:
    action = str(meta.get("action") or "").casefold()
    if action == "baseline":
        return "baseline"
    if action == "switch_failed" or meta.get("print_status") == "failed":
        return "failed"
    if action == "outsourced":
        return "outsourced"
    if "printed" in action or meta.get("print_status") in ("success", "submitted"):
        return "awaiting_verification"
    if action == "saved":
        return "pending_print"
    return "handled"


def normalize_state(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise RuntimeError("The order-processing state must be a JSON object.")

    state = copy.deepcopy(value)
    for key, expected_type in (
        ("packages", dict),
        ("sellers_seen", list),
        ("in_progress", dict),
        ("events", list),
    ):
        if key not in state:
            state[key] = expected_type()
        elif not isinstance(state[key], expected_type):
            raise RuntimeError(f"The order-processing state field '{key}' is invalid.")

    for package_id, meta in state["packages"].items():
        if not isinstance(meta, dict):
            raise RuntimeError(
                f"The order-processing record for package {package_id} is invalid."
            )
        meta.setdefault("shipmentPackageId", str(package_id))
        meta.setdefault("status", _legacy_status(meta))
        if meta["status"] not in {
            "detected",
            "retrying",
            "failed",
            "baseline",
            "outsourced",
            "awaiting_verification",
            "verified",
            "pending_print",
            "submission_unknown",
            "pending_review",
            "printing",
            "handled",
        }:
            raise RuntimeError(
                f"The order-processing record for package {package_id} has an invalid status."
            )
        meta.setdefault("print_status", "submitted" if "printed" in str(meta.get("action") or "") else "unknown")

    for package_id, progress in state["in_progress"].items():
        if not isinstance(progress, dict):
            raise RuntimeError(
                f"The retry record for package {package_id} is invalid."
            )
    if any(not isinstance(event, dict) for event in state["events"]):
        raise RuntimeError("The order-processing event list contains an invalid entry.")

    return state


def load_state(state_file: str | Path | None = None) -> dict[str, Any]:
    path = Path(state_file) if state_file is not None else get_data_path(STATE_FILENAME)
    if not path.exists():
        return empty_state()
    try:
        with path.open("r", encoding="utf-8") as file:
            raw_state = json.load(file)
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(
            f"Could not read order-processing state at '{path}'; automatic printing is blocked to prevent duplicates."
        ) from exc
    return normalize_state(raw_state)


def _timestamp_key(value: Any) -> float:
    if not value:
        return float("-inf")
    try:
        parsed = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return float("-inf")
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=TR_TZ)
    return parsed.timestamp()


def _merge_states(current: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
    merged = copy.deepcopy(current)

    for package_id, new_meta in incoming["packages"].items():
        old_meta = merged["packages"].get(package_id)
        if old_meta is None:
            merged["packages"][package_id] = copy.deepcopy(new_meta)
            continue
        if old_meta.get("status") == "verified" and new_meta.get("status") != "verified":
            continue
        if _timestamp_key(new_meta.get("at")) >= _timestamp_key(old_meta.get("at")):
            merged["packages"][package_id] = copy.deepcopy(new_meta)

    merged["sellers_seen"] = list(
        dict.fromkeys(current["sellers_seen"] + incoming["sellers_seen"])
    )
    merged["in_progress"] = copy.deepcopy(current["in_progress"])
    for package_id, new_progress in incoming["in_progress"].items():
        old_progress = merged["in_progress"].get(package_id)
        if old_progress is None or _timestamp_key(new_progress.get("updated_at")) >= _timestamp_key(
            old_progress.get("updated_at")
        ):
            merged["in_progress"][package_id] = copy.deepcopy(new_progress)
    for package_id, meta in merged["packages"].items():
        retryable_pending = (
            meta.get("status") == "pending_print"
            and meta.get("action") == "printer_unavailable"
        )
        if meta.get("status") not in ("detected", "retrying", "printing") and not retryable_pending:
            merged["in_progress"].pop(package_id, None)

    event_ids = {
        event.get("event_id")
        for event in current["events"]
        if isinstance(event, dict) and event.get("event_id")
    }
    merged["events"] = copy.deepcopy(current["events"])
    for event in incoming["events"]:
        if not isinstance(event, dict):
            raise RuntimeError("The order-processing event list contains an invalid entry.")
        event_id = event.get("event_id")
        if not event_id or event_id not in event_ids:
            merged["events"].append(copy.deepcopy(event))
            if event_id:
                event_ids.add(event_id)

    for key, value in incoming.items():
        if key not in ("packages", "sellers_seen", "in_progress", "events"):
            merged[key] = copy.deepcopy(value)
    return merged


def save_state(state: dict[str, Any], state_file: str | Path | None = None) -> None:
    from PySide6.QtCore import QLockFile

    path = Path(state_file) if state_file is not None else get_data_path(STATE_FILENAME)
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = QLockFile(str(path) + ".lock")
    if not lock.tryLock(5000):
        if lock.error() == QLockFile.LockError.LockFailedError:
            raise TimeoutError("Timed out waiting to save order-processing state.")
        raise OSError(f"Could not lock order-processing state: {lock.error()}")

    try:
        current = load_state(path)
        merged = _merge_states(current, normalize_state(state))
        temporary_path = path.with_suffix(path.suffix + ".tmp")
        with temporary_path.open("w", encoding="utf-8") as file:
            json.dump(merged, file, ensure_ascii=False, indent=1)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary_path, path)
        state.clear()
        state.update(merged)
    finally:
        lock.unlock()


def add_event(
    state: dict[str, Any],
    package_id: str,
    seller_id: str,
    event_type: str,
    at: str | None = None,
    **details: Any,
) -> dict[str, Any]:
    event = {
        "event_id": uuid.uuid4().hex,
        "package_id": str(package_id),
        "seller": str(seller_id or ""),
        "type": event_type,
        "at": at or timestamp(),
    }
    event.update(details)
    state["events"].append(event)
    return event


def transition_package(
    state: dict[str, Any],
    package: Mapping[str, Any],
    status: str,
    *,
    action: str,
    print_status: str | None = None,
    event_type: str | None = None,
    error: str | None = None,
    now: datetime | None = None,
    **details: Any,
) -> dict[str, Any]:
    package_id = package_identity(package)
    seller = package.get("_seller") or {}
    seller_id = str(seller.get("id") or "")
    at = timestamp(now)
    meta = state["packages"].setdefault(package_id, {})
    previous_at = meta.get("at")
    previous_action = str(meta.get("action") or "")
    previous_print_status = str(meta.get("print_status") or "")
    address = package.get("shipmentAddress") or {}
    customer_name = ""
    if isinstance(address, Mapping):
        customer_name = str(address.get("fullName") or "").strip()
    if not customer_name:
        customer_name = " ".join(
            str(name).strip()
            for name in (
                package.get("customerFirstName"),
                package.get("customerLastName"),
            )
            if name and str(name).strip()
        )

    meta.update(
        {
            "shipmentPackageId": package_id,
            "orderNumber": str(package.get("orderNumber") or ""),
            "seller": seller_id,
            "customer": customer_name,
            "carrier": str(
                package.get("cargoProviderName")
                or package.get("cargoProviderCode")
                or ""
            ),
            "tracking": str(package.get("cargoTrackingNumber") or ""),
            "status": status,
            "action": action,
            "at": at,
            "last_error": error,
        }
    )
    meta.setdefault("first_seen_at", at)
    if status in ("awaiting_verification", "verified") and not meta.get("printed_at"):
        meta["printed_at"] = (
            previous_at
            if status == "verified"
            and (
                "printed" in previous_action
                or previous_print_status in ("success", "submitted")
            )
            else at
        )
    if status == "verified":
        meta["verified_at"] = at
        if previous_action == "outsourced" and not meta.get("outsourced_at"):
            meta["outsourced_at"] = previous_at or at
        elif previous_action == "baseline" and not meta.get("baseline_at"):
            meta["baseline_at"] = previous_at or at
    elif status == "failed":
        meta["failed_at"] = at
    elif status == "outsourced":
        meta["outsourced_at"] = at
    if print_status is not None:
        meta["print_status"] = print_status
    meta.update(details)
    if event_type:
        add_event(state, package_id, seller_id, event_type, at=at, **details)
    return meta


def recover_interrupted_prints(state: dict[str, Any]) -> bool:
    changed = False
    for package_id, meta in state["packages"].items():
        if meta.get("status") != "printing":
            continue
        meta["status"] = "submission_unknown"
        meta["print_status"] = "unknown"
        meta["action"] = "submission_unknown"
        meta["last_error"] = (
            "Luma stopped during printer submission. Check the Windows print queue before retrying."
        )
        meta["at"] = timestamp()
        add_event(
            state,
            str(package_id),
            str(meta.get("seller") or ""),
            "submission_unknown",
            at=meta["at"],
            order_number=str(meta.get("orderNumber") or ""),
        )
        changed = True
    return changed


def mark_label_verified(reference: Mapping[str, Any]) -> None:
    package_id = str(reference.get("package_id") or "").strip()
    if not package_id:
        return
    state = load_state()
    meta = state["packages"].get(package_id)
    if meta is not None and meta.get("status") == "verified":
        return

    package = {
        "shipmentPackageId": package_id,
        "orderNumber": reference.get("order_number"),
        "cargoTrackingNumber": reference.get("barcode"),
        "_seller": {"id": reference.get("seller_id")},
        "shipmentAddress": {"fullName": reference.get("customer_name")},
    }
    transition_package(
        state,
        package,
        "verified",
        action="verified",
        print_status="verified",
        event_type="label_verified",
    )
    save_state(state)
