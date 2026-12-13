"""Run an isolated offline acceptance check from the checkout root."""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

from campaign_planner.paths import SOURCE


def verify(check_archive=False):
    root = Path.cwd()
    source = SOURCE
    with tempfile.TemporaryDirectory(prefix="campaign-check-") as folder:
        work = Path(folder)
        (work / "dataset").symlink_to(root / "dataset", target_is_directory=True)
        target = work / "code"
        archive = root / "code.zip"
        if check_archive:
            with zipfile.ZipFile(archive) as z:
                if z.testzip() or len(set(z.namelist())) != len(z.namelist()):
                    raise ValueError("Damaged or duplicate archive members")
                for entry in z.namelist():
                    if entry.endswith("/"):
                        continue
                    path = Path(entry)
                    if path.is_absolute() or ".." in path.parts or path.name == ".env":
                        raise ValueError(f"Unexpected archive entry {entry}")
                    if (source / path).read_bytes() != z.read(entry):
                        raise ValueError(f"Archive differs from checkout: {entry}")
                z.extractall(target)
            print("Archive integrity and source comparison passed", flush=True)
        else:
            shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__", ".venv"))
        env = dict(os.environ, HR_OFFLINE="1", HR_SAMPLE_DIR=str(work))

        def run(*args):
            subprocess.run(
                [sys.executable, str(target / "main.py"), *args], cwd=work, env=env, check=True
            )

        subprocess.run(
            [sys.executable, "-m", "unittest", "discover", "-s", str(target), "-p", "test_*.py"],
            cwd=work,
            env=env,
            check=True,
        )
        if not (target / "evaluation/traces.jsonl").exists():
            print("Offline tests passed. A complete Gemini trace is needed for scored reproduction.")
            return
        run("--replay")
        run("evaluate")
        for name in (
            "output.csv",
            "code/evaluation/evaluation.md",
            "code/evaluation/usage_report.md",
            "code/evaluation/traces.jsonl",
        ):
            expected = root / name
            if expected.exists() and expected.read_bytes() != (work / name).read_bytes():
                raise ValueError(f"Reproduction failed for {name}")
        digest = hashlib.sha256((work / "output.csv").read_bytes()).hexdigest()
        print("Offline reproduction passed. CSV SHA-256", digest)


def main(argv=None):
    parser = argparse.ArgumentParser(prog="main.py verify", description=__doc__)
    parser.add_argument(
        "--archive", action="store_true", help="Also verify code.zip matches the checkout"
    )
    verify(parser.parse_args(argv).archive)
