"""PostgreSQL persistence (Phase 10): configuration, SQLAlchemy 2.x models, sessions, migrations, importers.

Opt-in. Nothing in the simulation core (``app.backtest``, ``app.risk``, ``app.signals``, ``app.features``,
``app.smc``, ``app.ml``) imports this package; a test enforces it. SQLite stays the default paper store.
"""
