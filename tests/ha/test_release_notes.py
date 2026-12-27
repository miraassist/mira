"""A release without a title or notes of its version ends before anything is
published (docs/releasing.md): the release workflow runs this script first."""

import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).parents[2] / "scripts" / "release-notes.sh"


@pytest.mark.parametrize(
    ("text", "version", "want", "fails"),
    [
        ("# 1.2.0: Something new\n\n## New\n\n- a\n", "v1.2.0", "1.2.0: Something new\n\n## New\n\n- a\n", ""),
        ("# 1.1.0: Something old\n\n- a\n", "v1.2.0", "", "no title for 1.2.0"),
        ("# 1.2.0\n\n- a\n", "v1.2.0", "", "no title for 1.2.0"),
        ("# 1.2.0:  \n\n- a\n", "v1.2.0", "", "no title for 1.2.0"),
        ("# 1.2.0: Something new\n\n", "v1.2.0", "", "no notes"),
        ("# 1.2.0: Something new\n\n- a\n", "main", "", "usage"),
    ],
)
def test_release_notes_script(tmp_path: Path, text: str, version: str, want: str, fails: str) -> None:
    (tmp_path / "scripts").mkdir()
    (tmp_path / "docs").mkdir()
    script = shutil.copy(SCRIPT, tmp_path / "scripts")
    (tmp_path / "docs" / "release-notes.md").write_text(text)
    done = subprocess.run(["bash", script, version], capture_output=True, text=True, check=False)
    assert done.stdout == want
    assert (done.returncode != 0) == bool(fails)
    assert fails in done.stderr
