import subprocess
import sys


def test_pipeline_side_imports_do_not_load_edge_libraries() -> None:
    """`pipeline/` may import the LLM contract, the prompt registry, models, and config, and nothing heavier."""
    code = (
        "import sys\n"
        "import factcheck.pipeline, factcheck.pipeline.extract, factcheck.pipeline.spans\n"
        "import factcheck.llm.client, factcheck.prompts.registry\n"
        "import factcheck.models, factcheck.config\n"
        "print(','.join(m for m in ('openai', 'typer', 'fastapi', 'sqlalchemy') if m in sys.modules))\n"
    )
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True)
    assert out.stdout.strip() == ""
