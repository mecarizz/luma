"""Desktop controls for fetching orders and verifying printed labels on phones."""
from __future__ import annotations

from datetime import datetime, time
from io import BytesIO
from typing import Any

import qrcode
from qrcode.image.svg import SvgPathImage
from PySide6.QtCore import QDate, Qt, QTimer
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtSvg import QSvgRenderer
from PySide6.QtWidgets import (
    QAbstractItemView,
    QButtonGroup,
    QDateEdit,
    QDialog,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMessageBox,
    QPushButton,
    QRadioButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from core.i18n import ask_yes_no, tr
from core.label_verification import (
    LabelVerificationServer,
    build_label_reference,
)
from core.seller_models import DEFAULT_STATUSES, SellerProfile


def _selected_date_range(
    today_mode: bool,
    start_date: QDate,
    end_date: QDate,
) -> tuple[datetime, datetime]:
    if today_mode:
        today = datetime.now().date()
        start = datetime.combine(today, time.min)
        end = datetime.combine(today, time.max)
        return start, end
    start_day = start_date.toPython()
    end_day = end_date.toPython()
    if start_day > end_day:
        raise ValueError("The start date must be on or before the end date.")
    return (
        datetime.combine(start_day, time.min),
        datetime.combine(end_day, time.max),
    )


def _qr_pixmap(url: str) -> QPixmap:
    code = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M,
        box_size=8,
        border=2,
    )
    code.add_data(url)
    code.make(fit=True)
    image = code.make_image(image_factory=SvgPathImage)
    buffer = BytesIO()
    image.save(buffer)
    renderer = QSvgRenderer(buffer.getvalue())
    if not renderer.isValid():
        raise RuntimeError("Could not render the phone setup QR code.")
    pixmap = QPixmap(240, 240)
    pixmap.fill(Qt.white)
    painter = QPainter(pixmap)
    renderer.render(painter)
    painter.end()
    return pixmap


class LabelVerificationDialog(QDialog):
    def __init__(
        self,
        profiles: list[SellerProfile],
        language: str = "en",
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.profiles = profiles
        self.language = language
        self._worker = None
        self._packages: list[dict[str, Any]] = []
        self._references: list[dict[str, Any] | None] = []
        self._display_references: list[dict[str, Any]] = []
        self._session_rows: dict[str, int] = {}
        self._fetch_errors: list[str] = []
        self._server: LabelVerificationServer | None = None

        self.setMinimumSize(900, 690)
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 16, 18, 16)
        root.setSpacing(12)

        self.heading = QLabel()
        self.heading.setObjectName("pageTitle")
        root.addWidget(self.heading)
        self.subtitle = QLabel()
        self.subtitle.setWordWrap(True)
        self.subtitle.setObjectName("muted")
        root.addWidget(self.subtitle)

        date_card = QFrame()
        date_card.setObjectName("panel")
        date_layout = QVBoxLayout(date_card)
        date_layout.setContentsMargins(12, 10, 12, 10)
        self.today_radio = QRadioButton()
        self.custom_radio = QRadioButton()
        self._date_group = QButtonGroup(self)
        self._date_group.addButton(self.today_radio)
        self._date_group.addButton(self.custom_radio)
        self.today_radio.setChecked(True)
        date_layout.addWidget(self.today_radio)
        date_layout.addWidget(self.custom_radio)

        range_row = QHBoxLayout()
        self.from_label = QLabel()
        self.start_date = QDateEdit(QDate.currentDate())
        self.start_date.setCalendarPopup(True)
        self.to_label = QLabel()
        self.end_date = QDateEdit(QDate.currentDate())
        self.end_date.setCalendarPopup(True)
        range_row.addWidget(self.from_label)
        range_row.addWidget(self.start_date)
        range_row.addSpacing(10)
        range_row.addWidget(self.to_label)
        range_row.addWidget(self.end_date)
        range_row.addStretch()
        date_layout.addLayout(range_row)
        root.addWidget(date_card)

        actions = QHBoxLayout()
        self.fetch_button = QPushButton()
        self.fetch_button.setObjectName("primaryButton")
        self.start_button = QPushButton()
        self.start_button.setObjectName("primaryButton")
        self.stop_button = QPushButton()
        self.stop_button.setObjectName("ghostButton")
        self.stop_button.setEnabled(False)
        actions.addWidget(self.fetch_button)
        actions.addWidget(self.start_button)
        actions.addWidget(self.stop_button)
        actions.addStretch()
        root.addLayout(actions)

        self.status_label = QLabel()
        self.status_label.setWordWrap(True)
        self.status_label.setObjectName("muted")
        root.addWidget(self.status_label)

        self.orders_table = QTableWidget(0, 7)
        self.orders_table.setAlternatingRowColors(True)
        self.orders_table.verticalHeader().setVisible(False)
        self.orders_table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.orders_table.horizontalHeader().setSectionResizeMode(QHeaderView.Stretch)
        self.orders_table.horizontalHeader().setSectionResizeMode(
            0, QHeaderView.ResizeToContents
        )
        self.orders_table.setMinimumHeight(190)
        root.addWidget(self.orders_table, 1)

        self.connection_panel = QFrame()
        self.connection_panel.setObjectName("panel")
        connection_layout = QHBoxLayout(self.connection_panel)
        connection_layout.setContentsMargins(12, 10, 12, 10)
        qr_layout = QVBoxLayout()
        qr_pair = QHBoxLayout()
        self.setup_qr_label = QLabel()
        self.scanner_qr_label = QLabel()
        for label in (self.setup_qr_label, self.scanner_qr_label):
            label.setFixedSize(180, 180)
            label.setAlignment(Qt.AlignCenter)
        qr_pair.addWidget(self.setup_qr_label)
        qr_pair.addWidget(self.scanner_qr_label)
        qr_layout.addLayout(qr_pair)
        self.setup_qr_caption = QLabel()
        self.scanner_qr_caption = QLabel()
        self.setup_qr_caption.setAlignment(Qt.AlignCenter)
        self.scanner_qr_caption.setAlignment(Qt.AlignCenter)
        qr_pair_captions = QHBoxLayout()
        qr_pair_captions.addWidget(self.setup_qr_caption)
        qr_pair_captions.addWidget(self.scanner_qr_caption)
        qr_layout.addLayout(qr_pair_captions)
        connection_layout.addLayout(qr_layout)
        self.connection_info = QLabel()
        self.connection_info.setWordWrap(True)
        self.connection_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        connection_layout.addWidget(self.connection_info, 1)
        self.connection_panel.setVisible(False)
        root.addWidget(self.connection_panel)

        self.fetch_button.clicked.connect(self.fetch_orders)
        self.start_button.clicked.connect(self.start_server)
        self.stop_button.clicked.connect(self.stop_server)
        self.today_radio.toggled.connect(self._update_date_controls)
        self.custom_radio.toggled.connect(self._update_date_controls)
        self.orders_table.itemChanged.connect(self._update_controls)

        self._poll_timer = QTimer(self)
        self._poll_timer.setInterval(800)
        self._poll_timer.timeout.connect(self._refresh_results)
        self.set_language(language)
        self._update_date_controls()
        self._update_controls()

    @property
    def server_running(self) -> bool:
        return self._server is not None and self._server.is_running

    @property
    def fetch_in_progress(self) -> bool:
        return self._worker is not None and self._worker.isRunning()

    def set_language(self, language: str) -> None:
        self.language = language
        self.setWindowTitle(tr("Verify Printed Labels", language))
        self.heading.setText(tr("Verify Printed Labels", language))
        self.subtitle.setText(
            tr(
                "Choose a date range, select the packages to check, then scan their shipping label barcodes.",
                language,
            )
        )
        self.today_radio.setText(tr("Today's orders", language))
        self.custom_radio.setText(tr("Custom date range", language))
        self.from_label.setText(tr("From:", language))
        self.to_label.setText(tr("To:", language))
        self.fetch_button.setText(tr("Fetch Orders for Verification", language))
        self.start_button.setText(tr("Start Verification Server", language))
        self.stop_button.setText(tr("Stop Verification Server", language))
        self.setup_qr_caption.setText(tr("1. Phone setup", language))
        self.scanner_qr_caption.setText(tr("2. Secure scanner", language))
        self.orders_table.setHorizontalHeaderLabels(
            [
                tr("Select / Status", language),
                tr("Order No.", language),
                tr("Package ID", language),
                tr("Store ID", language),
                tr("Customer", language),
                tr("Barcode on label", language),
                tr("Scans", language),
            ]
        )
        self._update_controls()

    def _update_date_controls(self, *_: Any) -> None:
        enabled = self.custom_radio.isChecked() and self._server is None
        self.start_date.setEnabled(enabled)
        self.end_date.setEnabled(enabled)

    def _update_controls(self, *_: Any) -> None:
        busy = self._worker is not None
        session_started = self._server is not None
        running = self.server_running
        selected = sum(
            1
            for row in range(self.orders_table.rowCount())
            if self.orders_table.item(row, 0) is not None
            and self.orders_table.item(row, 0).checkState() == Qt.Checked
        )
        self.fetch_button.setEnabled(
            not busy and not session_started and bool(self.profiles)
        )
        self.start_button.setEnabled(
            not busy and not session_started and selected > 0 and bool(self._packages)
        )
        self.stop_button.setEnabled(running)
        self.today_radio.setEnabled(not session_started and not busy)
        self.custom_radio.setEnabled(not session_started and not busy)
        self._update_date_controls()

    def fetch_orders(self) -> None:
        if self._worker is not None:
            return
        if not self.profiles:
            QMessageBox.information(
                self,
                tr("Verify Printed Labels", self.language),
                tr("No seller profiles are configured.", self.language),
            )
            return
        try:
            start_date, end_date = _selected_date_range(
                self.today_radio.isChecked(),
                self.start_date.date(),
                self.end_date.date(),
            )
        except ValueError:
            QMessageBox.warning(
                self,
                tr("Invalid date range", self.language),
                tr("The start date must be on or before the end date.", self.language),
            )
            return

        from ui_orders import _FetchOrdersWorker

        self.status_label.setText(tr("Fetching packages for verification...", self.language))
        self._packages = []
        self._references = []
        self._display_references = []
        self._session_rows = {}
        self._fetch_errors = []
        self.orders_table.setRowCount(0)
        worker = _FetchOrdersWorker(
            self.profiles,
            max_orders=None,
            start_date=start_date,
            end_date=end_date,
            statuses_override=DEFAULT_STATUSES,
        )
        worker.completed.connect(self._on_orders_fetched)
        worker.finished.connect(self._on_fetch_finished)
        self._worker = worker
        self._update_controls()
        worker.start()

    def _on_orders_fetched(self, result: tuple[list[dict[str, Any]], list[str]]) -> None:
        self._packages, self._fetch_errors = result
        self._references = [
            build_label_reference(package) for package in self._packages
        ]
        self._display_references = []
        self.orders_table.blockSignals(True)
        self.orders_table.setRowCount(0)
        for reference in self._references:
            if reference is None:
                continue
            row = self.orders_table.rowCount()
            self._display_references.append(reference)
            self.orders_table.insertRow(row)
            selection = QTableWidgetItem()
            selection.setFlags(
                (selection.flags() | Qt.ItemIsUserCheckable) & ~Qt.ItemIsEditable
            )
            selection.setCheckState(Qt.Checked)
            self.orders_table.setItem(row, 0, selection)
            self.orders_table.setItem(
                row, 1, QTableWidgetItem(reference["order_number"] or "—")
            )
            self.orders_table.setItem(
                row, 2, QTableWidgetItem(reference["package_id"] or "—")
            )
            self.orders_table.setItem(
                row, 3, QTableWidgetItem(reference["seller_id"] or "—")
            )
            self.orders_table.setItem(
                row, 4, QTableWidgetItem(reference["customer_name"] or "—")
            )
            barcode_text = reference["barcode"] or tr(
                "Order/package ID fallback", self.language
            )
            self.orders_table.setItem(row, 5, QTableWidgetItem(barcode_text))
            self.orders_table.setItem(row, 6, QTableWidgetItem("0"))
        self.orders_table.blockSignals(False)

        count = self.orders_table.rowCount()
        if self._fetch_errors:
            self.status_label.setText(
                tr(
                    "Fetched {count} package(s), but {failed} seller request(s) failed. Only successful results are included.",
                    self.language,
                ).format(count=count, failed=len(self._fetch_errors))
            )
        else:
            self.status_label.setText(
                tr(
                    "Fetched {count} package(s). Select the ones to verify.",
                    self.language,
                ).format(count=count)
            )
        if not count:
            self.status_label.setText(
                tr(
                    "No eligible packages were found for this date range.",
                    self.language,
                )
            )
        self._update_controls()

    def _on_fetch_finished(self) -> None:
        self._worker = None
        self._update_controls()

    def _selected_references(self) -> list[dict[str, Any]]:
        selected = []
        for row in range(self.orders_table.rowCount()):
            item = self.orders_table.item(row, 0)
            if item is not None and item.checkState() == Qt.Checked:
                selected.append(self._display_references[row])
        return selected

    def start_server(self) -> None:
        references = self._selected_references()
        if not references:
            return
        if self._fetch_errors and not ask_yes_no(
            self,
            tr("Incomplete order list", self.language),
            tr(
                "One or more seller requests failed. Start verification with the partial order list?",
                self.language,
            ),
            self.language,
        ):
            return

        server = None
        try:
            server = LabelVerificationServer(references)
            addresses = server.start()
            setup_pixmap = _qr_pixmap(addresses["setup_url"])
            scanner_pixmap = _qr_pixmap(addresses["scanner_url"])
        except (OSError, RuntimeError, ValueError) as exc:
            if server is not None and server.is_running:
                server.stop()
            QMessageBox.critical(
                self,
                tr("Could not start verification server", self.language),
                tr("The verification server could not be started:\n{error}", self.language).format(
                    error=exc
                ),
            )
            return

        self._server = server
        self._session_rows = {}
        self.setup_qr_label.setPixmap(
            setup_pixmap.scaled(
                self.setup_qr_label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
        )
        self.scanner_qr_label.setPixmap(
            scanner_pixmap.scaled(
                self.scanner_qr_label.size(), Qt.KeepAspectRatio, Qt.SmoothTransformation
            )
        )
        self.connection_info.setText(
            tr(
                "Scan this QR code to open phone setup. Install and trust the local certificate, then open the secure scanner link below.\n\nScanner: {scanner_url}\n\nCertificate download: {ca_url}\n\nReference dataset: {data_path}\n\nLocal network addresses: {local_ips}",
                self.language,
            ).format(
                scanner_url=addresses["scanner_url"],
                ca_url=addresses["ca_download_url"],
                data_path=server.session.data_path,
                local_ips=addresses["local_ips"],
            )
        )
        self.connection_panel.setVisible(True)
        self.status_label.setText(
            tr(
                "Verification server running. {count} package(s) are in the shared session.",
                self.language,
            ).format(count=len(references))
        )
        self.orders_table.blockSignals(True)
        for row in range(self.orders_table.rowCount()):
            checkbox = self.orders_table.item(row, 0)
            checkbox.setFlags(checkbox.flags() & ~Qt.ItemIsUserCheckable)
            if checkbox.checkState() == Qt.Checked:
                reference = self._display_references[row]
                self._session_rows[reference["id"]] = row
                checkbox.setText(tr("Not verified", self.language))
            else:
                checkbox.setText(tr("Not selected", self.language))
        self.orders_table.blockSignals(False)
        self._poll_timer.start()
        self._refresh_results()
        self._update_controls()

    def _refresh_results(self) -> None:
        if not self.server_running:
            return
        snapshot = self._server.session.snapshot()
        expected_by_id = {entry["id"]: entry for entry in snapshot["expected"]}
        for reference_id, row in self._session_rows.items():
            entry = expected_by_id.get(reference_id)
            if entry is not None:
                item = self.orders_table.item(row, 0)
                item.setText(
                    tr(
                        "Verified" if entry["status"] == "verified" else "Not verified",
                        self.language,
                    )
                )
                self.orders_table.item(row, 6).setText(str(entry["scans"]))
        self.status_label.setText(
            tr(
                "{verified} verified, {pending} not verified, {duplicates} duplicate scan(s), {unexpected} unexpected barcode(s).",
                self.language,
            ).format(
                verified=snapshot["verified_count"],
                pending=snapshot["not_verified_count"],
                duplicates=snapshot["duplicate_count"],
                unexpected=snapshot["unexpected_count"],
            )
        )

    def stop_server(self) -> None:
        if self._server is None:
            return
        self._poll_timer.stop()
        try:
            self._server.stop()
        except (OSError, RuntimeError) as exc:
            QMessageBox.warning(
                self,
                tr("Could not stop verification server", self.language),
                tr("The verification server did not stop cleanly:\n{error}", self.language).format(
                    error=exc
                ),
            )
            return
        self.status_label.setText(
            tr("Verification server stopped. Results were saved to the dataset file.", self.language)
        )
        self._update_controls()

    def closeEvent(self, event) -> None:
        if self._worker is not None and self._worker.isRunning():
            QMessageBox.information(
                self,
                tr("Order fetch in progress", self.language),
                tr("Wait for the order fetch to finish before closing this window.", self.language),
            )
            event.ignore()
            return
        if self.server_running:
            try:
                self._server.stop()
                self._poll_timer.stop()
            except (OSError, RuntimeError) as exc:
                QMessageBox.warning(
                    self,
                    tr("Could not stop verification server", self.language),
                    tr("The verification server did not stop cleanly:\n{error}", self.language).format(
                        error=exc
                    ),
                )
                event.ignore()
                return
        event.accept()
