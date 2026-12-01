"""Order processing reporting and metrics aggregation engine.

Derives fulfillment statistics, daily throughput, seller distributions, and CSV
exports directly from persistent state (printed_packages.json) and unknown registry.
"""
from __future__ import annotations

import csv
import json
import os
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Dict, List

from core.order_state import TR_TZ, load_state as load_order_state, local_now



@dataclass
class SummaryStats:
    total_packages: int = 0
    printed_count: int = 0
    outsourced_count: int = 0
    mixed_count: int = 0
    failed_count: int = 0
    retrying_count: int = 0
    pending_print_count: int = 0
    submission_unknown_count: int = 0
    verified_count: int = 0
    baseline_count: int = 0
    unknown_products_count: int = 0
    by_seller: Dict[str, Dict[str, int]] = field(default_factory=dict)
    by_day: Dict[str, Dict[str, int]] = field(default_factory=dict)
    by_carrier: Dict[str, int] = field(default_factory=dict)


class ReportingEngine:
    def __init__(
        self,
        state_file: str = "printed_packages.json",
        unknown_file: str = "unknown_products.json",
    ):
        self.state_file = state_file
        self.unknown_file = unknown_file

    def _load_state(self) -> Dict[str, Any]:
        return load_order_state(self.state_file)

    def _load_unknown_count(self) -> int:
        if not os.path.exists(self.unknown_file):
            return 0
        try:
            with open(self.unknown_file, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise RuntimeError(f"Could not read unknown-products registry: {exc}") from exc
        if not isinstance(data, dict):
            raise RuntimeError("The unknown-products registry must be a JSON object.")
        return len(data)

    @staticmethod
    def _local_day(value: Any) -> str:
        if not value:
            return "unknown_date"
        try:
            parsed = datetime.fromisoformat(str(value))
        except (TypeError, ValueError):
            return "unknown_date"
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=TR_TZ)
        else:
            parsed = parsed.astimezone(TR_TZ)
        return parsed.date().isoformat()

    def get_summary(self) -> SummaryStats:
        state = self._load_state()
        packages = state.get("packages", {})
        stats = SummaryStats(
            total_packages=len(packages),
            unknown_products_count=self._load_unknown_count(),
        )
        active_statuses = {
            "failed",
            "retrying",
            "pending_print",
            "submission_unknown",
            "pending_review",
        }
        daily_ids: dict[str, dict[str, set[str]]] = defaultdict(
            lambda: {
                "total": set(),
                "printed": set(),
                "outsourced": set(),
                "mixed": set(),
                "failed": set(),
                "baseline": set(),
                "verified": set(),
                "retrying": set(),
                "pending_print": set(),
                "submission_unknown": set(),
            }
        )
        event_types = {
            "printer_submitted": "printed",
            "manual_print_submitted": "printed",
            "outsourced_saved": "outsourced",
            "processing_failed": "failed",
            "print_failed": "failed",
            "baseline": "baseline",
            "label_verified": "verified",
            "cargo_switch_retry": "retrying",
            "print_blocked": "pending_print",
            "submission_unknown": "submission_unknown",
        }
        packages_with_outcome_events = set()
        for event in state.get("events", []):
            if not isinstance(event, dict):
                raise RuntimeError("The order-processing event list contains an invalid entry.")
            category = event_types.get(str(event.get("type") or ""))
            if not category:
                continue
            package_id = str(event.get("package_id") or "")
            day = self._local_day(event.get("at"))
            if not package_id or day == "unknown_date":
                continue
            daily_ids[day][category].add(package_id)
            daily_ids[day]["total"].add(package_id)
            if category == "printed" and event.get("kind") == "mixed":
                daily_ids[day]["mixed"].add(package_id)
            if category in (
                "printed",
                "outsourced",
                "failed",
                "baseline",
                "retrying",
                "pending_print",
                "submission_unknown",
            ):
                packages_with_outcome_events.add(package_id)

        for pid, meta in packages.items():
            if not isinstance(meta, dict):
                raise RuntimeError(f"The order-processing record for package {pid} is invalid.")
            action = str(meta.get("action") or "")
            kind = meta.get("kind", "")
            seller = str(meta.get("seller") or "unknown")
            carrier = meta.get("carrier") or "unspecified"
            status = str(meta.get("status") or "")
            print_status = str(meta.get("print_status") or "")

            # Counters
            if status == "baseline" or action == "baseline":
                stats.baseline_count += 1
            if status == "retrying":
                stats.retrying_count += 1
            if status == "pending_print":
                stats.pending_print_count += 1
            if status == "submission_unknown":
                stats.submission_unknown_count += 1
            if status == "verified":
                stats.verified_count += 1
            if status in active_statuses or action == "switch_failed" or print_status == "failed":
                stats.failed_count += 1
            if status in ("awaiting_verification", "verified") or (
                "printed" in action and print_status not in ("failed", "not_submitted")
            ) or print_status in ("success", "submitted", "verified"):
                stats.printed_count += 1
                if kind == "mixed":
                    stats.mixed_count += 1
            if status == "outsourced" or action == "outsourced" or kind == "outsourced":
                stats.outsourced_count += 1

            # Carrier
            stats.by_carrier[carrier] = stats.by_carrier.get(carrier, 0) + 1

            # Seller breakdown
            s_dict = stats.by_seller.setdefault(
                seller,
                {"total": 0, "printed": 0, "outsourced": 0, "mixed": 0, "failed": 0, "baseline": 0},
            )
            s_dict["total"] += 1
            if status == "baseline" or action == "baseline":
                s_dict["baseline"] += 1
            if status in active_statuses or action == "switch_failed" or print_status == "failed":
                s_dict["failed"] += 1
            if status in ("awaiting_verification", "verified") or (
                "printed" in action and print_status not in ("failed", "not_submitted")
            ) or print_status in ("success", "submitted", "verified"):
                s_dict["printed"] += 1
                if kind == "mixed":
                    s_dict["mixed"] += 1
            if status == "outsourced" or action == "outsourced" or kind == "outsourced":
                s_dict["outsourced"] += 1

            if str(pid) in packages_with_outcome_events:
                continue
            legacy_categories = []
            if status == "baseline" or action == "baseline":
                legacy_categories.append("baseline")
            if status in ("awaiting_verification", "verified") or (
                "printed" in action and print_status not in ("failed", "not_submitted")
            ) or print_status in ("success", "submitted", "verified"):
                legacy_categories.append("printed")
            if status == "outsourced" or action == "outsourced" or kind == "outsourced":
                legacy_categories.append("outsourced")
            if status == "failed" or action == "switch_failed" or print_status == "failed":
                legacy_categories.append("failed")
            if status == "retrying":
                legacy_categories.append("retrying")
            if status == "pending_print":
                legacy_categories.append("pending_print")
            if status == "submission_unknown":
                legacy_categories.append("submission_unknown")
            for category in legacy_categories:
                category_timestamp = {
                    "printed": meta.get("printed_at"),
                    "outsourced": meta.get("outsourced_at"),
                    "failed": meta.get("failed_at"),
                    "baseline": meta.get("baseline_at"),
                }.get(category) or meta.get("at")
                category_day = self._local_day(category_timestamp)
                if category_day == "unknown_date":
                    continue
                daily_ids[category_day][category].add(str(pid))
                daily_ids[category_day]["total"].add(str(pid))
                if category == "printed" and kind == "mixed":
                    daily_ids[category_day]["mixed"].add(str(pid))

        for day, categories in daily_ids.items():
            stats.by_day[day] = {
                category: len(package_ids)
                for category, package_ids in categories.items()
            }

        return stats

    def get_outsourced_orders(
        self,
        today_only: bool = False,
        now: datetime | None = None,
    ) -> List[Dict[str, Any]]:
        """Retrieve historical or today's outsourced orders from state."""
        state = self._load_state()
        packages = state.get("packages", {})
        today_str = local_now(now).date().isoformat()
        outsourced_events = {}
        for event in state.get("events", []):
            if isinstance(event, dict) and event.get("type") == "outsourced_saved":
                package_id = str(event.get("package_id") or "")
                if package_id:
                    outsourced_events[package_id] = str(event.get("at") or "")
        results = []

        for pid, meta in sorted(packages.items(), key=lambda x: str(x[1].get("at") or ""), reverse=True):
            action = meta.get("action", "")
            kind = meta.get("kind", "")
            if str(pid) in outsourced_events or action == "outsourced" or kind in ("outsourced", "mixed"):
                ts = (
                    outsourced_events.get(str(pid))
                    or str(meta.get("outsourced_at") or "")
                    or str(meta.get("at") or "")
                )
                day = self._local_day(ts)
                if today_only and day != today_str:
                    continue
                results.append({
                    "package_id": pid,
                    "order_number": meta.get("orderNumber") or pid,
                    "customer": meta.get("customer") or "—",
                    "seller": meta.get("seller") or "—",
                    "carrier": meta.get("carrier") or "—",
                    "kind": kind or "outsourced",
                    "at": ts,
                    "pdf": meta.get("pdf") or "",
                    "lines": meta.get("lines") or [],
                })
        return results

    def export_history_to_csv(self, out_path: str) -> int:
        """Export sanitized persistent package records to CSV with UTF-8 BOM."""
        state = self._load_state()
        packages = state.get("packages", {})

        fields = [
            "package_id",
            "order_number",
            "seller",
            "tracking_number",
            "carrier",
            "kind",
            "action",
            "print_status",
            "pdf_status",
            "last_error",
            "processed_at",
        ]

        count = 0
        with open(out_path, "w", newline="", encoding="utf-8-sig") as f:
            writer = csv.DictWriter(f, fieldnames=fields)
            writer.writeheader()
            for pid, meta in sorted(packages.items(), key=lambda x: x[1].get("at") or "", reverse=True):
                row = {
                    "package_id": pid,
                    "order_number": meta.get("orderNumber") or "",
                    "seller": meta.get("seller") or "",
                    "tracking_number": meta.get("tracking") or "",
                    "carrier": meta.get("carrier") or "",
                    "kind": meta.get("kind") or "",
                    "action": meta.get("action") or "",
                    "print_status": meta.get("print_status") or ("success" if "printed" in meta.get("action", "") else "skipped"),
                    "pdf_status": meta.get("pdf_status") or ("success" if meta.get("pdf") else "skipped"),
                    "last_error": meta.get("last_error") or "",
                    "processed_at": meta.get("at") or "",
                }
                writer.writerow(row)
                count += 1

        return count

    # Alias for backward compatibility
    export_audit_csv = export_history_to_csv
