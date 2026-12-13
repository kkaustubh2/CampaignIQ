"""Collect a complete Gemini run with a durable checkpoint and visible progress."""

import argparse
import fcntl
import json
import os
import re
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock
from time import sleep

from campaign_planner.agent import replay_case, solve, CaseReplayError
from campaign_planner.commands.run import run
from campaign_planner.evidence.archive import Archive, requests
from campaign_planner.reasoning.gemini import GeminiRequestError, model_name, pace_collection
from campaign_planner.reasoning.trace import load_cache, replay_models


class Checkpoint:
    def __init__(self, path):
        self.path = path
        self.lock = Lock()

    @contextmanager
    def open(self, *args, **kwargs):
        with self.lock, self.path.open(*args, **kwargs) as stream:
            yield stream

    def recover_tail(self):
        if not self.path.exists():
            return
        data = self.path.read_bytes()
        end = data.rfind(b"\n") + 1
        tail = data[end:]
        if not tail:
            return
        try:
            json.loads(tail)
        except (ValueError, UnicodeDecodeError):
            with self.path.with_suffix(".partial").open("ab") as evidence:
                evidence.write(tail + b"\n")
                evidence.flush()
                os.fsync(evidence.fileno())
            with self.path.open("rb+") as stream:
                stream.truncate(end)
                stream.flush()
                os.fsync(stream.fileno())
        else:
            with self.path.open("ab") as stream:
                stream.write(b"\n")
                stream.flush()
                os.fsync(stream.fileno())

    def progress(self, message):
        print(message, flush=True)
        with self.path.with_suffix(".progress.log").open("a", encoding="utf-8") as sink:
            print(datetime.now(timezone.utc).isoformat(timespec="seconds"), message, file=sink)


def solve_with_retry(packet, cache, model, checkpoint):
    try:
        return solve(packet, cache, model_id=model, checkpoint=checkpoint)
    except GeminiRequestError as exc:
        if exc.status == 429 and "per minute" in str(exc).casefold():
            retry = re.search(r"retry in (\d+)s", str(exc), re.I)
            delay = int(retry[1]) + 1 if retry else 60
        elif exc.status in (500, 502, 503, 504) or (
            exc.status is None and "timeout" in str(exc).casefold()
        ):
            delay = 5
        else:
            raise
        sleep(delay)
        return solve(packet, cache, model_id=model, checkpoint=checkpoint)


def collect(path, workers, model):
    checkpoint = Checkpoint(path)
    checkpoint.recover_tail()
    cache = load_cache(path) if path.exists() else {}
    models = replay_models(cache) if cache else ()
    archive = Archive()
    cases = requests()
    pending_cases = []
    unresolved = {}
    counts = Counter()
    try:
        for request in cases:
            if not cache:
                pending_cases.append(request)
                continue
            try:
                replay_case(archive.packet(request), cache, models)
            except CaseReplayError as exc:
                previous = exc.errors.get(model)
                if previous and previous.exhausted:
                    unresolved[request["case_id"]] = str(previous)
                else:
                    pending_cases.append(request)
            else:
                counts["completed"] += 1
        checkpoint.progress(
            f"{model}: {counts['completed']}/{len(cases)} validated from {len(cache)} saved exchanges"
        )
        remaining = iter(pending_cases)

        def schedule(pool, tasks):
            request = next(remaining, None)
            if request:
                future = pool.submit(solve_with_retry, archive.packet(request), cache, model, checkpoint)
                tasks[future] = request["case_id"]

        stopped = False
        with ThreadPoolExecutor(max_workers=workers) as pool:
            tasks = {}
            for _ in range(workers):
                schedule(pool, tasks)
            while tasks:
                finished, _ = wait(tasks, return_when=FIRST_COMPLETED)
                for future in finished:
                    case = tasks.pop(future)
                    try:
                        future.result()
                    except Exception as exc:
                        detail = str(exc) if isinstance(exc, ValueError) else type(exc).__name__
                        unresolved[case] = detail
                        checkpoint.progress(f"{case} pending: {detail}")
                        if isinstance(exc, GeminiRequestError) and exc.status in (401, 403, 429):
                            stopped = True
                    else:
                        counts["completed"] += 1
                        if counts["completed"] % 10 == 0:
                            checkpoint.progress(
                                f"{counts['completed']}/{len(cases)} validated; {len(cache)} saved exchanges"
                            )
                if not stopped:
                    for _ in finished:
                        schedule(pool, tasks)
        for request in remaining:
            unresolved[request["case_id"]] = "Collection paused before this case started"
        status = path.with_suffix(".unresolved.tsv")
        temporary = status.with_suffix(".tmp")
        temporary.write_text(
            "".join(f"{cid}\t{reason}\n" for cid, reason in sorted(unresolved.items())),
            encoding="utf-8",
        )
        temporary.replace(status)
        checkpoint.progress(f"{counts['completed']}/{len(cases)} validated; {len(cache)} saved exchanges")
    finally:
        archive.close()
    if counts["completed"] != len(cases):
        return 1
    run(offline=True, checkpoint=path)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="main.py collect", description=__doc__)
    parser.add_argument("--checkpoint", type=Path, default=Path(".checkpoints/gemini-scored.jsonl"))
    parser.add_argument("--workers", type=int, default=4, choices=range(1, 9))
    parser.add_argument("--model", help="Gemini model for cases that still lack a validated plan")
    parser.add_argument(
        "--rpm", type=int, default=14, choices=range(1, 16),
        help="Maximum live request starts per minute (default: 14)",
    )
    args = parser.parse_args(argv)
    args.checkpoint.parent.mkdir(parents=True, exist_ok=True)
    with args.checkpoint.with_suffix(".lock").open("a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            parser.exit(1, "A collector is already using this checkpoint.\n")
        model = args.model or model_name()
        if not model.startswith("gemini-"):
            parser.error("--model requires a Gemini model ID")
        pace_collection(args.rpm)
        return collect(args.checkpoint, args.workers, model)
