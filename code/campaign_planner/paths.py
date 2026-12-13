"""Paths shared by the run, audit, and review commands."""

import os
from pathlib import Path
from tempfile import gettempdir

SOURCE = Path(__file__).resolve().parents[1]
DATA = Path.cwd() / "dataset"
OUTPUT = Path("output.csv")
EVALUATION_DIR = SOURCE / "evaluation"
TRACE = EVALUATION_DIR / "traces.jsonl"


def sample_files():
    directory = Path(os.getenv("HR_SAMPLE_DIR", gettempdir()))
    return directory / "hr-samples.csv", directory / "hr-samples.jsonl"
