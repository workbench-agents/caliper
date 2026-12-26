"""plugin/lib/bounded.sh, sourced by a shell as the hooks source it."""

import shutil
import subprocess
import time
from pathlib import Path

import pytest

LIB = Path(__file__).parents[3] / "plugin" / "lib" / "bounded.sh"
SHELLS = [s for s in ("sh", "dash", "bash") if shutil.which(s)]


def run(shell: str, script: str) -> tuple[subprocess.CompletedProcess[str], float]:
    started = time.monotonic()
    result = subprocess.run(
        [shell, "-c", f'. "{LIB}"\n{script}'], capture_output=True, text=True, check=False, timeout=20
    )
    return result, time.monotonic() - started


@pytest.mark.parametrize("shell", SHELLS)
def test_a_command_that_ends_keeps_its_output_and_status_and_is_not_waited_past(shell: str) -> None:
    result, took = run(shell, "out=$(bounded 10 sh -c 'echo out; echo err >&2; exit 3'); echo \"$? $out\"")

    assert (result.stdout, result.stderr) == ("3 out\n", "err\n")
    assert took < 5


@pytest.mark.parametrize("shell", SHELLS)
def test_a_hanging_command_is_stopped_with_all_it_started(shell: str, tmp_path: Path) -> None:
    # A grandchild that ignores the first signal and holds the pipe: left alive, it would hold $( ) for 30 seconds.
    (tmp_path / "deep").write_text(f"trap '' TERM\necho $$ >{tmp_path}/pid\nsleep 30\nsleep 30\n")

    result, took = run(shell, f"out=$(bounded 1 sh -c 'echo some; sh {tmp_path}/deep; echo late'); echo \"$? $out\"")

    assert (result.stdout, result.stderr) == ("124 some\n", "")
    assert took < 6
    pid = (tmp_path / "pid").read_text().strip()
    assert subprocess.run(["ps", "-p", pid], capture_output=True, check=False).returncode == 1


@pytest.mark.parametrize("shell", SHELLS)
def test_a_command_that_ends_at_once_leaves_no_timer_behind(shell: str) -> None:
    run(shell, "for i in 1 2 3 4 5 6 7 8 9 10; do bounded 4321 true; done")

    running = subprocess.run(["ps", "-A", "-o", "args="], capture_output=True, text=True, check=True).stdout
    assert running.splitlines().count("sleep 4321") <= 1
