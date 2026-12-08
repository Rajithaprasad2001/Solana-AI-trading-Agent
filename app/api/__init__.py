"""Read-only REST API (FastAPI, /api/v1) over the PostgreSQL store.

Every route is GET; every request runs in a READ ONLY database transaction. There is no route that creates
orders, changes paper accounts or reaches an exchange: paper commands stay in the CLI (python -m app.paper).
"""
