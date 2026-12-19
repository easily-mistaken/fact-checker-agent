"""The background worker (spec 0009): runs the pipeline on queued articles, resuming from stored state.

Imports only `pipeline`, `llm.client`, `prompts.registry`, `store` (the port), `models`, and `config`.
Never `openai`, Typer, Rich, FastAPI, SQLAlchemy, psycopg, Alembic, `factcheck.db`, or `factcheck.evals`.
"""
