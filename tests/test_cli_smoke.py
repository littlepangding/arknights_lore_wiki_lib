import subprocess
import sys

import pytest

CLI_SCRIPTS = [
    "scripts.kb_build",
    "scripts.kb_query",
    "scripts.kb_summarize",
    "scripts.kb_relations",
    "scripts.kb_health",
    "scripts.kb_source_pack",
    "scripts.kb_audit_claim",
    "scripts.kb_audit_wiki",
    "scripts.kb_consistency",
    "scripts.compile_website",
    "scripts.find_new_stories",
    "scripts.find_new_chars",
    "scripts.find_chars_in_new_stories",
    "scripts.get_story_wiki",
    "scripts.get_char_wiki_v3",
]


@pytest.mark.parametrize("script", CLI_SCRIPTS)
def test_cli_help(script: str) -> None:
    result = subprocess.run(
        [sys.executable, "-m", script, "--help"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, (
        f"{script} --help exited {result.returncode}\n"
        f"stdout:\n{result.stdout}\nstderr:\n{result.stderr}"
    )
