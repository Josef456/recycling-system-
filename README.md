# Recycling Inventory System (Flask + SQLite)

Tracks intake and weighing, purchase costs, sorting/processing, stock, sales, losses and rejects, supplier payments and buyer receipts, and profit by material (weighted-average costing). Includes transaction correction/void controls, inventory alerts, date-based reports, party statements, printable receipts/invoices, downloadable/restorable SQLite backups, staff roles and an activity log.

## Run in VS Code
```bash
python -m venv .venv
.venv\Scripts\activate        # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
$env:SECRET_KEY = python -c "import secrets; print(secrets.token_hex(32))"
python app.py
```
Open http://127.0.0.1:5000. The database file `recycling.db` is created automatically.
All pages require sign-in. On a fresh database, initialize the first administrator with username `Admin` and password `admin`, then change that password from the account page. Add staff users from **Users & audit**. Administrators can download and restore backups from the same page. Set a stable, unpredictable `SECRET_KEY` so sessions remain valid across restarts; if omitted, a secure random key is generated for that run. Debug mode is disabled by default.

Inventory transaction corrections are permitted only when there are no later inventory movements on the affected material(s). This guard avoids silently corrupting weighted-average COGS; correct later movements first. Voided records remain in the audit trail and are excluded from balances and reports. Printable documents can be saved as PDFs from the browser's print dialog. Reports support daily, monthly, and custom date ranges.

## Files
- `app.py` - routes and business logic (edit here to add features)
- `schema.sql` - database tables
- `templates/` - HTML pages (Jinja)
- `static/style.css` - styling

## Settings (environment variables)
`SECRET_KEY` (recommended), `CURRENCY` (default UGX), `DB_PATH`.
`PORT` optionally changes the local HTTP port (default `5000`).

## PHP API
`api.php` provides a token-protected read-only inventory summary for PHP integrations. Set `PHP_API_TOKEN`, optionally set `DB_PATH`, then run PHP's server beside the app:

```powershell
php -S 127.0.0.1:8080
```

Request the API with `X-API-Token: your-token`. JavaScript is included in `static/app.js` for interactions such as mobile navigation and table filtering.
