"""Hermetic differential testing harness against live tailwind-merge and tailwindcss.

Installs npm packages strictly into a chmod-0700 session scratch directory outside
the repository root and removes it on teardown. Zero Node artifacts ever touch the repo.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from collections.abc import Iterator
from pathlib import Path

import pytest

_DIFF_DIR = Path(__file__).resolve().parent
if str(_DIFF_DIR) not in sys.path:
    sys.path.insert(0, str(_DIFF_DIR))

from diff_oracle import (  # noqa: E402
    TAILWIND_MERGE_VERSION,
    TAILWINDCSS_VERSION,
    DiffNodeEnv,
)


def _skip_or_fail(reason: str) -> None:
    if os.environ.get("PYWIND_REQUIRE_DIFF") == "1":
        pytest.fail(reason)
    pytest.skip(reason)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "differential: live differential parity tests against tailwind-merge and tailwindcss",
    )


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    diff_dir = Path(__file__).resolve().parent
    for item in items:
        item_path = Path(str(item.path)).resolve()
        if diff_dir in item_path.parents:
            item.add_marker(pytest.mark.differential)


@pytest.fixture(scope="session")
def diff_node_env(tmp_path_factory: pytest.TempPathFactory) -> Iterator[DiffNodeEnv]:
    node_bin = shutil.which("node")
    npm_bin = shutil.which("npm")
    if node_bin is None or npm_bin is None:
        _skip_or_fail("node and npm are required for differential tests.")
        raise AssertionError("unreachable")

    scratch = tmp_path_factory.mktemp("pywind_diff")
    os.chmod(scratch, 0o700)
    try:
        env = {
            **os.environ,
            "npm_config_update_notifier": "false",
            "npm_config_audit": "false",
            "npm_config_fund": "false",
        }
        proc = subprocess.run(
            [
                npm_bin,
                "install",
                "--ignore-scripts",
                "--no-audit",
                "--no-fund",
                "--no-save",
                "--prefer-offline",
                "--prefix",
                str(scratch),
                f"tailwind-merge@{TAILWIND_MERGE_VERSION}",
                f"tailwindcss@{TAILWINDCSS_VERSION}",
            ],
            check=False,
            capture_output=True,
            text=True,
            timeout=60,
            env=env,
        )
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip()[:400]
            _skip_or_fail(
                f"Failed to install npm oracles in scratch dir (rc={proc.returncode}): {detail}"
            )
            raise AssertionError("unreachable")
        yield DiffNodeEnv(node_bin=node_bin, scratch_dir=scratch)
    except subprocess.TimeoutExpired:
        _skip_or_fail("Timed out installing npm oracles for differential tests.")
        raise AssertionError("unreachable") from None
    finally:
        shutil.rmtree(scratch, ignore_errors=True)
