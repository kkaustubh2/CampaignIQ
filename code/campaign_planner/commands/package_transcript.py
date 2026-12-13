"""After closing Codex, package only reviewed session exports staged per repository instructions."""

import argparse
import json
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile


def main(argv=None):
    parser = argparse.ArgumentParser(prog="main.py package-transcript", description=__doc__)
    parser.add_argument(
        "--reviewed",
        required=True,
        action="store_true",
        help="Confirm staged copies were checked for private data and completeness",
    )
    parser.parse_args(argv)
    files = sorted(Path("agent-trace/codex").glob("rollout-*.jsonl"))
    if not files:
        parser.error("Stage the reviewed finished rollout in agent-trace/codex first")
    for path in files:
        if path.is_symlink() or not path.resolve().is_relative_to(Path.cwd()):
            parser.error("Use staged copies only")
        with path.open() as f:
            meta = json.loads(next(f))
            if meta["type"] != "session_meta" or meta["payload"]["cwd"] != str(Path.cwd()):
                parser.error("Unexpected checkout")
            for line in f:
                json.loads(line)
    inner = Path("agent-trace.zip")
    outer = Path("chat_transcript.zip")
    if inner.exists() or outer.exists():
        parser.error("Move earlier archives aside first")
    for name, entries in [(inner, files), (outer, [Path("log.txt"), inner])]:
        with ZipFile(name, "x", ZIP_DEFLATED) as z:
            for file in entries:
                z.write(file)
        with ZipFile(name) as z:
            if z.testzip() or z.namelist() != [str(x) for x in entries]:
                raise ValueError(name)
            print(name, z.namelist())
