import unittest
from datetime import datetime, time

from PySide6.QtCore import QDate
from PySide6.QtWidgets import QApplication

from ui_label_verification import (
    LabelVerificationDialog,
    _qr_pixmap,
    _selected_date_range,
)
from ui_orders import OrdersTab


class TestLabelVerificationUi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def test_custom_range_includes_the_entire_end_date(self):
        start, end = _selected_date_range(
            False,
            QDate(2026, 11, 3),
            QDate(2026, 11, 5),
        )

        self.assertEqual(start, datetime(2026, 11, 3, 0, 0))
        self.assertEqual(end, datetime.combine(end.date(), time.max))
        self.assertEqual(end.date().isoformat(), "2026-11-05")

    def test_phone_setup_qr_renders_as_a_desktop_pixmap(self):
        pixmap = _qr_pixmap("http://192.168.1.10:12345/setup")

        self.assertEqual((pixmap.width(), pixmap.height()), (240, 240))

    def test_orders_tab_opens_a_non_modal_verification_window(self):
        tab = OrdersTab()

        tab.open_label_verification()
        dialog = tab._verification_dialog

        self.assertIsNotNone(dialog)
        assert dialog is not None
        self.assertFalse(dialog.isModal())
        dialog.close()
        self.app.processEvents()
        self.assertIsNone(tab._verification_dialog)

    def test_verification_table_shows_store_and_customer_details(self):
        dialog = LabelVerificationDialog([])
        package = {
            "_seller": {"id": "store-123"},
            "orderNumber": "order-456",
            "shipmentPackageId": "package-789",
            "shipmentAddress": {"fullName": "Ada Lovelace"},
            "cargoTrackingNumber": "tracking-000",
        }

        dialog._on_orders_fetched(([package], []))

        table = dialog.orders_table
        self.assertEqual(table.item(0, 3).text(), "store-123")
        self.assertEqual(table.item(0, 4).text(), "Ada Lovelace")
        self.assertEqual(table.item(0, 6).text(), "0")
        dialog.close()


if __name__ == "__main__":
    unittest.main()
