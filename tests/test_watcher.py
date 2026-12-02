"""Unit tests for watcher state management, DHL switching, and refetch identity validation."""
import json
import os
import shutil
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

import trendyol_watcher as tw
from core.order_state import (
    empty_state,
    load_state as read_order_state,
    save_state as write_order_state,
    timestamp as state_timestamp,
    transition_package,
)


class TestWatcher(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()

    def tearDown(self):
        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_refetch_as_dhl_strict_id_matching(self):
        """Verify that refetch_as_dhl NEVER accepts a different package with matching orderNumber."""
        target_pkg = {
            "orderNumber": "1001",
            "shipmentPackageId": 999111,
            "cargoProviderName": "Yurtiçi Kargo",
        }
        other_pkg = {
            "orderNumber": "1001",
            "shipmentPackageId": 999222,  # Different package ID from same order!
            "cargoProviderName": "DHL eCommerce Marketplace",
        }

        with patch.object(tw.tl, "fetch_packages", return_value=[other_pkg]):
            with patch.object(tw.time, "sleep", return_value=None):
                opts = SimpleNamespace(status=["Picking"])
                result = tw.refetch_as_dhl(target_pkg, opts, tries=2)
                # Must be None! Must NOT return other_pkg!
                self.assertIsNone(result)

    def test_refetch_as_dhl_success_on_match(self):
        target_pkg = {
            "orderNumber": "1001",
            "shipmentPackageId": 999111,
            "cargoProviderName": "Yurtiçi Kargo",
        }
        dhl_updated_pkg = {
            "orderNumber": "1001",
            "shipmentPackageId": 999111,  # Exact matching package ID!
            "cargoProviderName": "DHL eCommerce Marketplace",
            "cargoTrackingNumber": 7280038706106453,
        }

        with patch.object(tw.tl, "fetch_packages", return_value=[dhl_updated_pkg]):
            with patch.object(tw.time, "sleep", return_value=None):
                opts = SimpleNamespace(status=["Picking"])
                result = tw.refetch_as_dhl(target_pkg, opts, tries=2)
                self.assertIsNotNone(result)
                self.assertEqual(result["shipmentPackageId"], 999111)
                self.assertEqual(result["cargoTrackingNumber"], 7280038706106453)

    def test_printer_readiness_passes_byte_pointer_to_get_printer(self):
        import ctypes
        from ctypes import wintypes

        get_printer = unittest.mock.Mock()

        def populate_printer_info(handle, level, buffer, size, required):
            if buffer is None:
                ctypes.cast(required, ctypes.POINTER(wintypes.DWORD)).contents.value = (
                    ctypes.sizeof(wintypes.DWORD)
                )
                return 0
            self.assertIsInstance(buffer, wintypes.LPBYTE)
            ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD)).contents.value = 0
            return 1

        get_printer.side_effect = populate_printer_info
        open_printer = unittest.mock.Mock(return_value=1)
        close_printer = unittest.mock.Mock(return_value=1)

        def set_handle(name, handle, defaults):
            ctypes.cast(
                handle, ctypes.POINTER(wintypes.HANDLE)
            ).contents.value = 123
            return 1

        open_printer.side_effect = set_handle
        winspool = SimpleNamespace(
            OpenPrinterW=open_printer,
            GetPrinterW=get_printer,
            ClosePrinter=close_printer,
        )
        with patch.object(tw.sys, "platform", "win32"):
            with patch.object(ctypes, "WinDLL", return_value=winspool):
                ready, reason = tw.printer_ready("Office printer")

        self.assertTrue(ready, reason)
        self.assertEqual(get_printer.call_count, 2)

    def test_persistent_state_atomic_save_and_recovery(self):
        state_file = os.path.join(self.test_dir, "printed_packages.json")
        with patch.object(tw, "STATE_FILE", state_file):
            state = tw.load_state()
            self.assertEqual(
                state,
                {"packages": {}, "sellers_seen": [], "in_progress": {}, "events": []},
            )

            # Record a package waiting for retry
            state["in_progress"]["333001"] = {
                "orderNumber": "10001",
                "retry_at": time.time() + 300,
                "switch_attempts": 1,
                "saved_pdf": "outsourced_labels/test.pdf",
            }
            tw.save_state(state)

            self.assertTrue(os.path.exists(state_file))
            reloaded = tw.load_state()
            self.assertIn("333001", reloaded["in_progress"])
            self.assertEqual(reloaded["in_progress"]["333001"]["switch_attempts"], 1)
            self.assertEqual(reloaded["in_progress"]["333001"]["saved_pdf"], "outsourced_labels/test.pdf")

    def test_baseline_marking(self):
        state_file = os.path.join(self.test_dir, "printed_packages.json")
        with patch.object(tw, "STATE_FILE", state_file):
            state = tw.load_state()
            seller = {"id": "674974", "key": "k", "secret": "s", "name": "Loria"}
            opts = SimpleNamespace(
                status=["Picking"],
                lookback_hours=48.0,
                outsourced_file="outsourced_products.txt",
                dry_run=False,
            )

            mock_packages = [
                {"orderNumber": "1001", "shipmentPackageId": 5001, "cargoProviderName": "DHL"},
                {"orderNumber": "1002", "shipmentPackageId": 5002, "cargoProviderName": "DHL"},
            ]
            with patch.object(tw.tl, "fetch_packages", return_value=mock_packages):
                attempts = {}
                tw.poll_once(opts, state, attempts, seller, baseline_only=True)

                self.assertIn("5001", state["packages"])
                self.assertEqual(state["packages"]["5001"]["action"], "baseline")
                self.assertIn("5002", state["packages"])
                self.assertEqual(state["packages"]["5002"]["action"], "baseline")

    def test_existing_package_is_not_reprinted_after_status_change(self):
        state = empty_state()
        package = {
                "shipmentPackageId": 5001,
                "orderNumber": "1001",
                "cargoProviderName": "DHL",
                "status": "Picking",
                "_seller": {"id": "674974"},
        }
        transition_package(
                state,
                package,
                "awaiting_verification",
                action="printed",
                print_status="submitted",
        )
        opts = SimpleNamespace(
                status=["Picking"],
                lookback_hours=48.0,
                outsourced_file="outsourced_products.txt",
                dry_run=False,
        )
        seller = {"id": "674974", "name": "Loria"}
        with patch.object(tw.tl, "fetch_packages", return_value=[package]):
                with patch.object(tw, "printer_ready", side_effect=AssertionError("should not print")):
                    tw.poll_once(opts, state, {}, seller)

        self.assertEqual(state["packages"]["5001"]["status"], "awaiting_verification")

    def test_offline_printer_records_pending_without_submitting(self):
        state = empty_state()
        package = {
                "shipmentPackageId": 5002,
                "orderNumber": "1002",
                "cargoProviderName": "DHL",
                "shipmentAddress": {"fullName": "Ada Lovelace"},
                "_seller": {"id": "674974"},
        }
        opts = SimpleNamespace(
                status=["Picking"],
                lookback_hours=48.0,
                outsourced_file="outsourced_products.txt",
                dry_run=False,
                mixed=False,
                no_switch=False,
                no_switch_outsourced=False,
                no_print=False,
                printer="Disconnected",
                label="standard",
                print_on_fail=False,
        )
        seller = {"id": "674974", "name": "Loria"}
        state_file = os.path.join(self.test_dir, "printed_packages.json")
        with patch.object(tw, "get_seller_cargo", return_value="TEX"):
                with patch.object(tw.tl, "load_outsourced", return_value=[]):
                    with patch.object(tw.tl, "fetch_packages", return_value=[package]):
                        with patch.object(tw, "is_target_cargo", return_value=True):
                            with patch.object(tw.tl, "route", return_value=("normal", True, False)):
                                with patch.object(tw, "printer_ready", return_value=(False, "offline")):
                                    with patch.object(
                                        tw,
                                        "send_to_printer",
                                        side_effect=AssertionError("must not submit"),
                                    ):
                                        with patch.object(
                                            tw,
                                            "STATE_FILE",
                                            state_file,
                                        ):
                                            tw.poll_once(opts, state, {}, seller)

        self.assertEqual(state["packages"]["5002"]["status"], "pending_print")
        self.assertEqual(state["packages"]["5002"]["print_status"], "not_submitted")
        self.assertEqual(state["events"][-1]["type"], "print_blocked")
        self.assertIn("5002", state["in_progress"])

        retry_at = state["in_progress"]["5002"]["retry_at"]
        with patch.object(tw, "STATE_FILE", state_file):
            with patch.object(tw, "get_seller_cargo", return_value="TEX"):
                with patch.object(tw.tl, "load_outsourced", return_value=[]):
                    with patch.object(tw.tl, "fetch_packages", return_value=[package]):
                        with patch.object(tw, "is_target_cargo", return_value=True):
                            with patch.object(tw.tl, "route", return_value=("normal", True, False)):
                                        with patch.object(tw, "printer_ready", return_value=(True, "")):
                                            with patch.object(tw, "reserve_print_numbers", return_value=None):
                                                with patch.object(tw, "make_label_pdf", return_value="label.pdf"):
                                                    with patch.object(tw, "send_to_printer", return_value=True):
                                                        with patch.object(
                                                            tw.time,
                                                            "time",
                                                            return_value=retry_at + 1,
                                                        ):
                                                            tw.poll_once(opts, state, {}, seller)

        self.assertEqual(
            state["packages"]["5002"]["status"],
            "awaiting_verification",
        )
        self.assertNotIn("5002", state["in_progress"])

    def test_exhausted_cargo_switch_is_recorded_as_failed_for_manual_recovery(self):
        state = empty_state()
        package = {
            "shipmentPackageId": 5006,
            "orderNumber": "1006",
            "cargoProviderName": "Yurtiçi",
            "_seller": {"id": "674974"},
        }
        opts = SimpleNamespace(
            status=["Picking"],
            lookback_hours=48.0,
            outsourced_file="outsourced_products.txt",
            dry_run=False,
            mixed=False,
            no_switch=False,
            no_switch_outsourced=False,
            print_on_fail=False,
        )
        seller = {"id": "674974", "name": "Loria"}
        state_file = os.path.join(self.test_dir, "printed_packages.json")
        with patch.object(tw, "STATE_FILE", state_file):
            with patch.object(tw, "get_seller_cargo", return_value="TEX"):
                with patch.object(tw.tl, "load_outsourced", return_value=[]):
                    with patch.object(tw.tl, "fetch_packages", return_value=[package]):
                        with patch.object(tw, "is_target_cargo", return_value=False):
                            with patch.object(tw.tl, "route", return_value=("normal", True, False)):
                                with patch.object(tw, "MAX_SWITCH_ATTEMPTS", 1):
                                    with patch.object(
                                        tw,
                                        "switch_to_cargo",
                                        return_value=(False, "API rejected switch"),
                                    ):
                                        tw.poll_once(opts, state, {}, seller)

        self.assertEqual(state["packages"]["5006"]["status"], "failed")
        self.assertEqual(state["packages"]["5006"]["action"], "switch_failed")
        self.assertNotIn("5006", state["in_progress"])

    def test_interrupted_print_is_unknown_and_not_retried(self):
        state_file = os.path.join(self.test_dir, "printed_packages.json")
        package = {
                "shipmentPackageId": 5003,
                "orderNumber": "1003",
                "_seller": {"id": "674974"},
        }
        with patch.object(tw, "STATE_FILE", state_file):
                state = tw.load_state(recover_interrupted=False)
                transition_package(
                    state,
                    package,
                    "printing",
                    action="printing",
                    print_status="pending",
                )
                tw.save_state(state)

                recovered = tw.load_state()
                self.assertEqual(
                    recovered["packages"]["5003"]["status"],
                    "submission_unknown",
                )
                self.assertEqual(recovered["events"][-1]["type"], "submission_unknown")

                opts = SimpleNamespace(
                    status=["Picking"],
                    lookback_hours=48.0,
                    outsourced_file="outsourced_products.txt",
                    dry_run=False,
                )
                with patch.object(tw.tl, "fetch_packages", return_value=[package]):
                    with patch.object(
                        tw,
                        "printer_ready",
                        side_effect=AssertionError("ambiguous submissions need review"),
                    ):
                        tw.poll_once(opts, recovered, {}, {"id": "674974", "name": "Loria"})

    def test_stale_writer_preserves_verification_and_concurrent_retry_state(self):
        state_file = os.path.join(self.test_dir, "printed_packages.json")
        package = {
            "shipmentPackageId": 5004,
            "orderNumber": "1004",
            "_seller": {"id": "674974"},
        }
        state = empty_state()
        transition_package(
            state,
            package,
            "awaiting_verification",
            action="printed",
            print_status="submitted",
        )
        write_order_state(state, state_file)
        stale_writer = read_order_state(state_file)

        verified_writer = read_order_state(state_file)
        transition_package(
            verified_writer,
            package,
            "verified",
            action="verified",
            print_status="verified",
        )
        write_order_state(verified_writer, state_file)

        retry_package = {
            "shipmentPackageId": 5005,
            "orderNumber": "1005",
            "_seller": {"id": "674974"},
        }
        current = read_order_state(state_file)
        transition_package(
            current,
            retry_package,
            "retrying",
            action="cargo_switch_retry",
        )
        current["in_progress"]["5005"] = {
            "retry_at": 123,
            "updated_at": state_timestamp(),
        }
        write_order_state(current, state_file)

        transition_package(
            stale_writer,
            package,
            "awaiting_verification",
            action="printed",
            print_status="submitted",
        )
        write_order_state(stale_writer, state_file)

        merged = read_order_state(state_file)
        self.assertEqual(merged["packages"]["5004"]["status"], "verified")
        self.assertEqual(merged["packages"]["5005"]["status"], "retrying")
        self.assertIn("5005", merged["in_progress"])

    def test_corrupt_state_fails_closed(self):
        state_file = os.path.join(self.test_dir, "printed_packages.json")
        with open(state_file, "w", encoding="utf-8") as file:
            file.write("{")

        with patch.object(tw, "STATE_FILE", state_file):
            with self.assertRaisesRegex(RuntimeError, "automatic printing is blocked"):
                tw.load_state()

if __name__ == "__main__":
    unittest.main()
