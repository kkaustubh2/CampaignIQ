"""Run the campaign planner and its support commands from the checkout root."""

import argparse
import sys
from importlib import import_module

COMMANDS = {
    "run": ("commands.run", "Generate campaign plans"),
    "collect": ("commands.collect", "Collect or resume the scored run"),
    "evaluate": ("evaluation.review", "Audit plans against the campaign archive"),
    "demo": ("commands.demo", "Inspect one campaign plan"),
    "score-samples": ("commands.score_samples", "Compare sample plans with the worked examples"),
    "verify": ("commands.verify", "Run offline tests and replay a saved scored run"),
    "robustness": ("commands.robustness", "Compare decisions for paraphrased requests"),
    "review": ("commands.browser", "Build the scored-case browser"),
    "package-transcript": ("commands.package_transcript", "Archive reviewed coding traces"),
}


def main():
    args = sys.argv[1:]
    if args in (["-h"], ["--help"]):
        commands = "\n".join(f"  {name:<20} {help_text}" for name, (_, help_text) in COMMANDS.items())
        parser = argparse.ArgumentParser(
            usage="%(prog)s [command] [options]",
            description=__doc__,
            epilog=f"Commands (default: run)\n{commands}",
            formatter_class=argparse.RawDescriptionHelpFormatter,
        )
        parser.print_help()
        return 0

    command = args.pop(0) if args and args[0] in COMMANDS else "run"
    module, _ = COMMANDS[command]
    return import_module(f"campaign_planner.{module}").main(args)


if __name__ == "__main__":
    raise SystemExit(main())
