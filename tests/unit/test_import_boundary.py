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
