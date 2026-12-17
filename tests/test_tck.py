"""Run the language-neutral FK TCK against the conformance shim.

Needs the ``go`` toolchain and a checkout of the combined spec repo (the
directory holding ``spec/tck``). Point ``FK_SPEC_DIR`` at it; otherwise this
test is skipped. Set ``FK_TEST_REDIS`` (host:port) to also run the redis cases.
"""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SPEC = os.environ.get("FK_SPEC_DIR")


@pytest.mark.skipif(not SPEC or not shutil.which("go"), reason="FK_SPEC_DIR and go are required")
def test_tck_passes(tmp_path):
    tck = Path(SPEC) / "spec" / "tck"
    runner = tmp_path / "fk-tck"
    subprocess.run(["go", "build", "-o", str(runner), "."], cwd=tck / "runner", check=True)
    cmd = [
        str(runner), "run", "-v",
        "-shim", f"{sys.executable} -m fragmented_keys.shim",
        "-cases", str(tck / "cases"),
        "-level", "metadata", "-profile", "all",
    ]
    redis = os.environ.get("FK_TEST_REDIS")
    if redis:
        cmd += ["-redis", redis]
    done = subprocess.run(cmd, capture_output=True, text=True)
    assert done.returncode == 0, done.stdout[-3000:] + done.stderr[-2000:]
    assert " 0 failed" in done.stdout
