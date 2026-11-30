# Luma Trendyol Manager

Luma is a Windows desktop app for managing Trendyol sellers, monitoring orders,
generating thermal labels, and maintaining a product catalog.

## Run from source

Use Python 3.10 or newer:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python ui_main.py
```

Add seller credentials through the Seller Config tab. Credentials and operational
data are stored locally under `%LOCALAPPDATA%\Luma` in the packaged app. For
security, never commit `.env`, seller profiles, product/order data, or logs.

Use the **Product Catalog** tab to search and filter products, add or edit
catalog entries, and remove products. Catalog edits are saved locally with
automatic backups.

Use **Stock Management** to fetch approved, live inventory for one configured
seller and edit stock quantities. Luma asks for confirmation before submitting
changes to Trendyol; it does not change the local product catalog. Trendyol
allows up to 1,000 SKU updates per request and a sellable quantity of up to
20,000 per SKU. The seller's API credentials must have product/inventory access.

The desktop app starts monitoring enabled sellers automatically. Depending on
their settings, it may change cargo providers and print labels. For a safe
standalone watcher check, use:

```powershell
python trendyol_watcher.py --dry-run --once
```

For manual handling, open **Orders & Labels**, fetch packages for a seller (or
all sellers), select the packages, and choose **Print as TEX**, **Print as DHL**,
or a carrier from the custom selection. Luma switches the selected packages in
Trendyol and refreshes them before printing so the labels use the new carrier's
tracking barcodes. The automatic watcher pauses during these manual operations.

To verify that labels were physically printed, open **Verify Printed Labels**
from **Orders & Labels**. Choose today's packages or an inclusive custom date
range, fetch the packages, and deselect any you do not want to check. Luma writes
the selected reference list and scan results as JSON under
`data\label_verification` (or `%LOCALAPPDATA%\Luma\data\label_verification` in
the packaged app), then starts a temporary local-network server. Use the
**Phone setup** QR code to download and trust Luma's local certificate on each
phone; camera access requires this trusted HTTPS step. Then scan the separate
**Secure scanner** QR code and allow camera access. The mobile page accepts
multiple phones and reports verified, pending, duplicate, and unexpected scans
back to Luma. Stop the server or close the verification window when finished.
Verification fetches use the Trendyol `Created` and `Picking` statuses regardless
of each seller profile's polling-status setting. Results include the Trendyol
store ID and customer name when the API returns them.

Luma's generated shipping-label barcode contains the carrier tracking number;
the verification list uses that value and also accepts an unambiguous order or
package ID as a fallback.

Use **Bookkeeping** to fetch orders for an inclusive date range and see one
compact row per purchased product, with the customer's name, district/city,
product, and price. Longer ranges are split into Trendyol's supported request
windows automatically. Results are ordered newest first; press **Ctrl+F** to
find and highlight matching customers, addresses, products, or prices.

The application interface supports English and Turkish. Use the **Language**
menu to change languages; the selection is saved for the next launch.
Choose each seller's printer in **Seller Config**. The list comes from printers
installed on the current PC; **Use system default printer** follows Windows'
default printer. For command-line use, `PRINTER_NAME` remains an optional
override.

## Build a Windows release

Install the build dependencies and run the build script:

```powershell
python -m pip install -r requirements-build.txt
.\build_windows.bat
```

The executable and release ZIP are created under `project_extras/dist/`, with
PyInstaller intermediate files under `project_extras/build/`. The public release
workflow runs when a version tag is pushed:

```powershell
git tag v1.2.1
git push origin v1.2.1
```

The tag must use `vMAJOR.MINOR.PATCH`. GitHub Actions builds the EXE, publishes
the ZIP, and includes its SHA-256 checksum. In the packaged app, Luma checks for
updates shortly after startup and then in the background every four hours.
Choose a two-, four-, or eight-hour interval in Settings, or turn off automatic
checks. Available updates download and verify in the background. The version
indicator in the lower-left shows when the running app is outdated and when an
update is ready.

Release authors can set an update's importance by adding exactly one line to
the GitHub release notes: `Luma-Update-Level: 1`, `Luma-Update-Level: 2`, or
`Luma-Update-Level: 3`. Omitting the line defaults to Level 1.

- **Level 1 (Normal):** non-blocking status notice shown once for that version.
- **Level 2 (Important):** prominent restart recommendation, with reminders no
  more often than every 24 hours.
- **Level 3 (Critical):** Luma waits for an active order operation to finish,
  pauses automatic monitoring, then requires a restart before further use.

Verified updates are installed to a versioned folder under
`%LOCALAPPDATA%\Luma\app`, and a version-specific desktop shortcut is created.
This per-user install does not require administrator permission and does not
overwrite the currently running executable. You can launch the new version
from the version indicator or use its desktop shortcut later. You can also choose
**Help > Check for Updates** to check manually. Releases are public, so only
publish data that is intended to be public.

For packaged-app diagnostics, use **System Logs** or inspect
`%LOCALAPPDATA%\Luma\watcher.log`. Logs include watcher startup, polling,
Trendyol HTTP status/request IDs, and printing outcomes; API keys, secrets, and
response bodies are not logged. The packaged app's data and log files belong
to the Windows account that runs Luma.

## Project layout

- `ui_*.py`, `app_controller.py`, `worker.py`: desktop app
- `trendyol_watcher.py`, `trendyol_labels.py`: watcher and label generation
- `core/`: shared configuration, seller, catalog, reporting, and update code
- `tests/`: offline tests; they do not call Trendyol or print
- `release_defaults/`: empty catalog and rules included in public builds
- `manage_products.py`, `reports.py`: companion command-line tools
- `.github/workflows/release.yml`: tagged Windows release workflow

Run tests with:

```powershell
python -m unittest discover -s tests -v
```
