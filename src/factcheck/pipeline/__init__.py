"""Pure pipeline core (extract, verify, synthesise), built in features 3 to 5.

Imports only `factcheck.llm.client`, `factcheck.prompts.registry`, `factcheck.models`,
and config values passed in. Never `openai`, FastAPI, SQLAlchemy, or Typer.
"""
