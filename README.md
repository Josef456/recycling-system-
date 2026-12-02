# Recycling Inventory System (Flask + SQLite)

Tracks intake and weighing, purchase costs, sorting/processing, stock, sales, losses and rejects, supplier payments and buyer receipts, and profit by material (weighted-average costing).

## Run in VS Code
```bash
python -m venv .venv
.venv\Scripts\activate        # Windows  (macOS/Linux: source .venv/bin/activate)
pip install -r requirements.txt
$env:APP_USERNAME = "admin"   # PowerShell; choose your own username/password
$env:APP_PASSWORD = "use-a-long-unique-password"
$env:SECRET_KEY = python -c "import secrets; print(secrets.token_hex(32))"
python app.py
```
Open http://127.0.0.1:5000. The database file `recycling.db` is created automatically.
All pages require sign-in. `APP_USERNAME` and `APP_PASSWORD` must be set before startup. Set a stable, unpredictable `SECRET_KEY` so sessions remain valid across restarts; if omitted, a secure random key is generated for that run. Debug mode is disabled by default.

## Files
- `app.py` - routes and business logic (edit here to add features)
- `schema.sql` - database tables
- `templates/` - HTML pages (Jinja)
- `static/style.css` - styling

## Settings (environment variables)
`APP_USERNAME`, `APP_PASSWORD` (required), `SECRET_KEY` (recommended), `CURRENCY` (default UGX), `DB_PATH`.
`PORT` optionally changes the local HTTP port (default `5000`).

## PHP API
`api.php` provides a token-protected read-only inventory summary for PHP integrations. Set `PHP_API_TOKEN`, optionally set `DB_PATH`, then run PHP's server beside the app:

```powershell
php -S 127.0.0.1:8080
```

Request the API with `X-API-Token: your-token`. JavaScript is included in `static/app.js` for interactions such as mobile navigation and table filtering.

## Ideas to add next
Edit/void transactions, invoices and receipts (PDF), multiple sites, weighbridge integration.
