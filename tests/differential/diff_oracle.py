"""Shared Node oracle runners for differential parity tests."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

TAILWIND_MERGE_VERSION = "3.7.3"
TAILWINDCSS_VERSION = "4.3.5"

_TW_MERGE_SCRIPT = r"""
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const scratch = process.argv[1];
const modPath = path.join(scratch, "node_modules/tailwind-merge/dist/bundle-mjs.mjs");
const { twMerge, extendTailwindMerge } = await import(pathToFileURL(modPath).href);

const payload = JSON.parse(fs.readFileSync(0, "utf8"));
const merger = payload.prefix
  ? extendTailwindMerge({ prefix: payload.prefix })
  : twMerge;
const out = payload.cases.map((item) => merger(item));
process.stdout.write(JSON.stringify(out));
"""

_TAILWINDCSS_SCRIPT = r"""
import fs from "node:fs";
import path from "node:path";
import { pathToFileURL } from "node:url";

const scratch = process.argv[1];
const twDir = path.join(scratch, "node_modules/tailwindcss");
const modPath = path.join(twDir, "dist/lib.mjs");
const { compile } = await import(pathToFileURL(modPath).href);

const loadStylesheet = async (id, _base) => {
  const file = id === "tailwindcss" ? path.join(twDir, "index.css") : path.join(twDir, id);
  return { path: file, base: path.dirname(file), content: fs.readFileSync(file, "utf8") };
};

const payload = JSON.parse(fs.readFileSync(0, "utf8"));
const compiler = await compile(payload.css, { loadStylesheet });
const out = compiler.build(payload.candidates);
process.stdout.write(out);
"""


@dataclass(frozen=True, slots=True)
class DiffNodeEnv:
    node_bin: str
    scratch_dir: Path


def run_tw_merge_oracle(
    node_env: DiffNodeEnv,
    cases: Sequence[str],
    *,
    prefix: str | None = None,
) -> list[str]:
    payload = json.dumps({"cases": list(cases), "prefix": prefix})
    proc = subprocess.run(
        [
            node_env.node_bin,
            "--input-type=module",
            "-e",
            _TW_MERGE_SCRIPT,
            str(node_env.scratch_dir),
        ],
        input=payload,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"tailwind-merge oracle failed: {proc.stderr.strip()}")
    result = json.loads(proc.stdout)
    assert isinstance(result, list)
    return [str(x) for x in result]


def run_tailwindcss_oracle(
    node_env: DiffNodeEnv,
    candidates: Sequence[str],
    *,
    css_input: str = '@import "tailwindcss";',
) -> str:
    payload = json.dumps({"css": css_input, "candidates": list(candidates)})
    proc = subprocess.run(
        [
            node_env.node_bin,
            "--input-type=module",
            "-e",
            _TAILWINDCSS_SCRIPT,
            str(node_env.scratch_dir),
        ],
        input=payload,
        check=False,
        capture_output=True,
        text=True,
        timeout=30,
    )
    if proc.returncode != 0:
        raise RuntimeError(f"tailwindcss oracle failed: {proc.stderr.strip()}")
    return proc.stdout
