import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest.mock import patch

from core.label_verification import (
    LabelVerificationSession,
    build_label_reference,
    build_label_references,
)


class TestLabelVerificationSession(unittest.TestCase):
    def setUp(self):
        self.package = {
            "_seller": {"id": "seller-1"},
            "orderNumber": "000123",
            "shipmentPackageId": 456,
            "cargoTrackingNumber": "TRACK-0007",
            "shipmentAddress": {"fullName": "Ada Lovelace"},
        }
        self.reference = build_label_reference(self.package)

    def test_scans_verify_then_count_duplicates_and_unexpected_codes(self):
        session = LabelVerificationSession([self.reference])

        first = session.scan(" TRACK-0007 ")
        duplicate = session.scan("TRACK-0007")
        unexpected = session.scan("NOT-IN-SESSION")

        self.assertEqual(first["status"], "verified")
        self.assertEqual(duplicate["status"], "duplicate")
        self.assertEqual(unexpected["status"], "unexpected")
        self.assertEqual(first["state"]["verified_count"], 1)
        self.assertEqual(first["state"]["not_verified_count"], 0)
        self.assertEqual(duplicate["state"]["duplicate_count"], 1)
        self.assertEqual(unexpected["state"]["unexpected_count"], 1)

    def test_order_and_package_ids_are_fallback_codes(self):
        session = LabelVerificationSession([self.reference])

        result = session.scan("000123")

        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["reference"]["package_id"], "456")

    def test_reference_includes_store_id_and_customer_name(self):
        self.assertEqual(self.reference["seller_id"], "seller-1")
        self.assertEqual(self.reference["customer_name"], "Ada Lovelace")

    def test_customer_name_falls_back_to_first_and_last_name(self):
        reference = build_label_reference(
            {
                "_seller": {"id": "seller-1"},
                "orderNumber": "000124",
                "customerFirstName": "Grace",
                "customerLastName": "Hopper",
            }
        )

        self.assertEqual(reference["customer_name"], "Grace Hopper")

    def test_ambiguous_tracking_code_is_unexpected_not_verified(self):
        first = dict(self.reference)
        second = dict(self.reference, id="seller-2:456", seller_id="seller-2")
        session = LabelVerificationSession([first, second])

        result = session.scan("TRACK-0007")

        self.assertEqual(result["status"], "unexpected")
        self.assertIn("more than one", result["message"])
        self.assertEqual(result["state"]["verified_count"], 0)
        self.assertEqual(result["state"]["not_verified_count"], 2)

    def test_concurrent_scans_are_serialized_and_persisted(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            session = LabelVerificationSession([self.reference], temp_dir)
            session.persist()

            with ThreadPoolExecutor(max_workers=8) as executor:
                results = list(
                    executor.map(
                        session.scan,
                        ["TRACK-0007"] * 8,
                    )
                )

            statuses = sorted(result["status"] for result in results)
            self.assertEqual(statuses.count("verified"), 1)
            self.assertEqual(statuses.count("duplicate"), 7)
            saved = json.loads(session.data_path.read_text(encoding="utf-8"))
            self.assertEqual(saved["duplicate_count"], 7)
            self.assertEqual(saved["expected"][0]["scans"], 8)
            self.assertFalse(Path(session.data_path.with_suffix(".json.tmp")).exists())

    def test_first_scan_marks_the_shared_order_state_verified_once(self):
        with tempfile.TemporaryDirectory() as temp_dir:
            data_dir = Path(temp_dir)
            with patch(
                "core.order_state.get_data_path",
                side_effect=lambda name: data_dir / name,
            ):
                session = LabelVerificationSession(
                    [self.reference],
                    data_dir,
                    record_order_state=True,
                )
                session.scan("TRACK-0007")
                session.scan("TRACK-0007")

            state = json.loads(
                (data_dir / "printed_packages.json").read_text(encoding="utf-8")
            )
            self.assertEqual(state["packages"]["456"]["status"], "verified")
            self.assertEqual(
                [event["type"] for event in state["events"]],
                ["label_verified"],
            )

    def test_reference_list_deduplicates_same_package_and_requires_an_identifier(self):
        references = build_label_references([self.package, self.package, {}])

        self.assertEqual(len(references), 1)
        self.assertIsNone(build_label_reference({}))


if __name__ == "__main__":
    unittest.main()
