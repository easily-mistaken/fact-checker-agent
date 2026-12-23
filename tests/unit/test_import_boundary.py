import subprocess
import sys


def test_pipeline_side_imports_do_not_load_edge_libraries() -> None:
    """`pipeline/` may import the LLM contract, the prompt registry, models, and config: no edge library, no evals."""
    code = (
        "import sys\n"
        "import factcheck.pipeline, factcheck.pipeline.extract, factcheck.pipeline.spans\n"
        "import factcheck.llm.client, factcheck.prompts.registry\n"
        "import factcheck.models, factcheck.config\n"
        "edges = ('openai', 'typer', 'fastapi', 'sqlalchemy', 'psycopg', 'alembic',\n"
        "         'factcheck.evals', 'factcheck.store')\n"
        "print(','.join(m for m in edges if m in sys.modules))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


def test_evals_modules_do_not_load_the_cli_libraries() -> None:
    """`evals/` computes and stores; printing and exit codes belong to `cli.py` (spec 0006, AC-19).

    typer and rich are blocked outright, so any import of them from evals (or what evals imports) fails.
    structlog only uses rich when it is available, so blocking it changes nothing there.
    """
    code = (
        "import sys, pkgutil, importlib\n"
        "sys.modules['typer'] = None\n"
        "sys.modules['rich'] = None\n"
        "import factcheck.evals\n"
        "for m in pkgutil.iter_modules(factcheck.evals.__path__):\n"
        "    importlib.import_module(f'factcheck.evals.{m.name}')\n"
        "loaded = [m for m in sys.modules if m.split('.')[0] in ('typer', 'rich') and sys.modules[m] is not None]\n"
        "print(','.join(sorted(loaded)))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def test_store_port_loads_no_database_driver() -> None:
    """`store.py` is the port: it imports only `models`, so callers never load SQLAlchemy or psycopg (spec 0007)."""
    code = (
        "import sys\n"
        "import factcheck.store\n"
        "print(','.join(m for m in ('sqlalchemy', 'psycopg', 'alembic', 'factcheck.db') if m in sys.modules))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


def test_db_modules_do_not_load_the_cli_llm_or_eval_libraries() -> None:
    """`db/` never imports typer, rich, openai, fastapi, or evals (spec 0007, AC-21). Each is blocked outright."""
    code = (
        "import sys, pkgutil, importlib\n"
        "blocked = ('typer', 'rich', 'openai', 'fastapi', 'factcheck.evals')\n"
        "for name in blocked:\n"
        "    sys.modules[name] = None\n"
        "import factcheck.db\n"
        "for m in pkgutil.iter_modules(factcheck.db.__path__):\n"
        "    importlib.import_module(f'factcheck.db.{m.name}')\n"
        "loaded = [m for m in sys.modules if m.split('.')[0] in blocked and sys.modules[m] is not None]\n"
        "loaded += [m for m in sys.modules if m.startswith('factcheck.evals') and sys.modules[m] is not None]\n"
        "print(','.join(sorted(loaded)))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def test_worker_modules_load_no_edge_library() -> None:
    """`worker/` depends only on ports, the pipeline, models, and config (spec 0009, AC-15).

    typer and rich are blocked outright; the other edges must simply not be loaded.
    """
    code = (
        "import sys, pkgutil, importlib\n"
        "sys.modules['typer'] = None\n"
        "sys.modules['rich'] = None\n"
        "import factcheck.worker\n"
        "names = [m.name for m in pkgutil.iter_modules(factcheck.worker.__path__)]\n"
        "for name in names:\n"
        "    importlib.import_module(f'factcheck.worker.{name}')\n"
        "edges = ('openai', 'fastapi', 'sqlalchemy', 'psycopg', 'alembic', 'factcheck.db', 'factcheck.evals')\n"
        "loaded = [m for m in sys.modules if m.split('.')[0] in ('typer', 'rich') and sys.modules[m] is not None]\n"
        "loaded += [m for m in edges if m in sys.modules]\n"
        "print(','.join(sorted(names)) + '|' + ','.join(sorted(loaded)))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    modules, loaded = out.stdout.strip().split("|")
    assert modules == "article,loop,plan"
    assert loaded == ""


def test_api_modules_load_no_storage_llm_or_cli_library() -> None:
    """`api/` maps HTTP to the `Store` port (spec 0010, AC-18): no driver, no LLM SDK, no CLI, no server.

    Each forbidden module is blocked outright, so an import of it from `api/` (or what `api/` imports) fails.
    """
    code = (
        "import sys, pkgutil, importlib\n"
        "blocked = ('openai', 'typer', 'rich', 'uvicorn', 'sqlalchemy', 'psycopg', 'alembic',\n"
        "           'factcheck.db', 'factcheck.worker', 'factcheck.evals', 'factcheck.cli')\n"
        "for name in blocked:\n"
        "    sys.modules[name] = None\n"
        "import factcheck.api\n"
        "names = [m.name for m in pkgutil.iter_modules(factcheck.api.__path__)]\n"
        "for name in names:\n"
        "    importlib.import_module(f'factcheck.api.{name}')\n"
        "loaded = [m for m in sys.modules if any(m == b or m.startswith(b + '.') for b in blocked)\n"
        "          and sys.modules[m] is not None]\n"
        "print(','.join(sorted(names)) + '|' + ','.join(sorted(loaded)))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    modules, loaded = out.stdout.strip().split("|")
    assert modules == "app,errors,limits,logs,schemas,streams,web"
    assert loaded == ""


def test_the_cli_does_not_load_fastapi_until_serve_runs() -> None:
    """`serve` imports FastAPI and uvicorn lazily, so other commands start fast (spec 0010, AC-15)."""
    code = "import sys, factcheck.cli\nprint(','.join(m for m in ('fastapi', 'uvicorn') if m in sys.modules))\n"
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


def test_llm_policy_modules_load_no_edge_library() -> None:
    """`llm.retry` and `llm.limiter` are pure policy: no SDK, CLI, database, or HTTP library (spec 0011, AC-18).

    typer and rich are blocked outright (structlog loads rich only when it is available); the rest must not load.
    """
    code = (
        "import sys\n"
        "sys.modules['typer'] = None\n"
        "sys.modules['rich'] = None\n"
        "import factcheck.llm.retry, factcheck.llm.limiter\n"
        "edges = ('openai', 'sqlalchemy', 'fastapi')\n"
        "print(','.join(m for m in edges if m in sys.modules))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == ""


def test_pipeline_imports_only_the_llm_contract() -> None:
    """`pipeline/` sees `llm.client` only, never the retry wrapper, the limiter, the adapter, or the fake."""
    code = (
        "import sys, pkgutil, importlib\n"
        "import factcheck.pipeline\n"
        "for m in pkgutil.iter_modules(factcheck.pipeline.__path__):\n"
        "    importlib.import_module(f'factcheck.pipeline.{m.name}')\n"
        "llm = sorted(m for m in sys.modules if m.startswith('factcheck.llm.'))\n"
        "print(','.join(llm))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == "factcheck.llm.client"
