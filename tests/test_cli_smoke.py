import subprocess
import sys

import pytest

CLI_SCRIPTS = [
    "scripts.kb.build",
    "scripts.kb.query",
    "scripts.kb.summarize",
    "scripts.kb.relations",
    "scripts.kb.health",
    "scripts.kb.source_pack",
    "scripts.kb.audit_claim",
    "scripts.kb.audit_wiki",
    "scripts.kb.consistency",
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
