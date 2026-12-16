import subprocess
import sys


def test_pipeline_side_imports_do_not_load_edge_libraries() -> None:
    """`pipeline/` may import the LLM contract, the prompt registry, models, and config: no edge library, no evals."""
    code = (
        "import sys\n"
        "import factcheck.pipeline, factcheck.pipeline.extract, factcheck.pipeline.spans\n"
        "import factcheck.llm.client, factcheck.prompts.registry\n"
        "import factcheck.models, factcheck.config\n"
        "edges = ('openai', 'typer', 'fastapi', 'sqlalchemy', 'factcheck.evals')\n"
        "print(','.join(m for m in edges if m in sys.modules))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""


def test_evals_modules_do_not_load_the_cli_libraries() -> None:
    """`evals/` computes and stores; printing and exit codes belong to `cli.py` (spec 0006, AC-19).

    structlog loads parts of rich itself (pretty tracebacks), so the check is that evals adds none beyond those.
    """
    code = (
        "import sys, pkgutil, importlib, structlog\n"
        "edge = lambda: {m for m in sys.modules if m.split('.')[0] in ('typer', 'rich')}\n"
        "before = edge()\n"
        "import factcheck.evals\n"
        "for m in pkgutil.iter_modules(factcheck.evals.__path__):\n"
        "    importlib.import_module(f'factcheck.evals.{m.name}')\n"
        "print(','.join(sorted(edge() - before)))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""
