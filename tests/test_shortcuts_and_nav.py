"""Unit tests for the modernized main window navigation, pages, and shortcuts."""
import unittest
from PySide6.QtWidgets import QApplication

from ui_main import LumaMainWindow


class TestNavigationAndShell(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.window = LumaMainWindow()

    def tearDown(self):
        self.window.close()

    def test_navigation_across_all_pages(self):
        self.assertEqual(len(self.window._pages), 9)
        self.assertEqual(self.window.tabs.count(), 9)

        expected_titles = [
            "Overview",
            "Orders & Labels",
            "Bookkeeping",
            "Seller Config",
            "Product Catalog",
            "Stock Management",
            "Reports",
            "Activity Logs",
            "Settings",
        ]

        for i, expected_title in enumerate(expected_titles):
            self.window.navigate(i)
            self.assertEqual(self.window.tabs.currentIndex(), i)
            self.assertTrue(self.window.nav_buttons[i].isChecked())

    def test_sidebar_click_changes_page_and_keeps_one_active_item(self):
        self.window.nav_buttons[8].click()
        self.app.processEvents()

        self.assertEqual(self.window.tabs.currentIndex(), 8)
        self.assertEqual(self.window.page_heading.text(), "Settings")
        self.assertEqual(
            sum(button.isChecked() for button in self.window.nav_buttons),
            1,
        )

    def test_language_switching_updates_all_nav_buttons(self):
        self.window.set_language("tr")
        self.assertIn("Genel Bakış", self.window.nav_buttons[0].text())
        self.assertIn("Siparişler", self.window.nav_buttons[1].text())
        self.assertIn("Muhasebe", self.window.nav_buttons[2].text())
        self.assertIn("Satıcı", self.window.nav_buttons[3].text())
        self.assertIn("Kataloğu", self.window.nav_buttons[4].text())
        self.assertIn("Stok Yönetimi", self.window.nav_buttons[5].text())
        self.assertIn("Raporlar", self.window.nav_buttons[6].text())
        self.assertIn("Sistem Kayıtları", self.window.nav_buttons[7].text())
        self.assertIn("Ayarlar", self.window.nav_buttons[8].text())

        self.window.set_language("en")
        self.assertIn("Overview", self.window.nav_buttons[0].text())

    def test_ctrl_f_and_escape_control_bookkeeping_search(self):
        self.window.show()
        self.window.navigate(2)
        self.window.tab_bookkeeping._on_orders_fetched(
            (
                [
                    {
                        "shipmentAddress": {"fullName": "Alice"},
                        "lines": [{"productName": "Blue blanket", "price": 10}],
                    }
                ],
                [],
            )
        )
        self.window.tab_bookkeeping._update_enabled()
        self.window.tab_bookkeeping.search_input.setText("Alice")
        self.app.processEvents()

        self.window._on_shortcut_find()
        self.assertTrue(self.window.tab_bookkeeping.search_input.hasFocus())
        self.assertEqual(
            self.window.tab_bookkeeping.search_input.selectedText(),
            "Alice",
        )

        self.window._on_shortcut_escape()
        self.assertEqual(self.window.tab_bookkeeping.search_input.text(), "")

    def test_monitoring_state_visual_indicators(self):
        self.window.set_monitoring_state(True)
        self.assertIn("ACTIVE", self.window.status_pill_badge.text())

        self.window.set_monitoring_state(False)
        self.assertIn("OFFLINE", self.window.status_pill_badge.text())


if __name__ == "__main__":
    unittest.main()
