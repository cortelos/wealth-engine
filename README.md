# Wealth Engine

A personal app to manage your portfolio, investments and expenses. It runs on your own
computer: a Python (FastAPI) backend, a SQLite database file, and pages in your browser.

## Requirements

- Windows, macOS or Linux
- [uv](https://docs.astral.sh/uv/) (installs Python for you)

Install uv on Windows (PowerShell):

```powershell
powershell -ExecutionPolicy ByPass -c "irm https://astral.sh/uv/install.ps1 | iex"
```

## Run the app

From this folder:

```powershell
uv sync
uv run uvicorn wealth_engine.main:app --reload
```

Then open <http://127.0.0.1:8000>.

On first run the database is created at `data\wealth.db`. That folder is ignored by Git,
so your financial data is never committed. Back it up by copying the file.

## Development

```powershell
uv run pytest          # run the tests
uv run ruff check .    # lint
uv run ruff format .   # format
```

Database schema changes use Alembic. Pending migrations are applied automatically when
the app starts. To create a new one:

```powershell
uv run alembic revision -m "describe the change"
```

## Project layout

```
src/wealth_engine/
  main.py        FastAPI app
  config.py      settings (database path, currency)
  db.py          database engine and migrations
  models/        database tables
  routes/        pages and API endpoints
  templates/     HTML pages (Jinja2)
  static/        CSS, logo, HTMX and Pico CSS
  migrations/    Alembic migrations
tests/           pytest tests
```

## Roadmap

1. Welcome page (done)
2. Accounts and mortgages (done)
3. Expenses
4. Investments
5. Portfolio dashboard
6. Backups and polish
