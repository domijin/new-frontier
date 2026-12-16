"""``nf-probe`` -- the trial-and-error command line.

    nf-probe docs                 # snapshot the published contract into the journal
    nf-probe experiment contract   # run one named experiment
    nf-probe journal --verify      # check the journal's hash chain
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from client.config import ClientConfig
from client.http import SpaceRaceClient

from .experiments import EXPERIMENTS
from .journal import DEFAULT_JOURNAL_PATH, ObservationJournal
from .runner import PUBLIC_DOCUMENTS, ProbeContext


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="nf-probe", description=__doc__)
    parser.add_argument(
        "--base-url",
        default=None,
        help="server base URL (default: $NEW_FRONTIER_BASE_URL, else the public server)",
    )
    parser.add_argument(
        "--journal",
        default=str(DEFAULT_JOURNAL_PATH),
        help=f"journal path (default: {DEFAULT_JOURNAL_PATH})",
    )
    parser.add_argument(
        "--snapshot-dir",
        default=None,
        help="also save fetched documents here",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("docs", help="snapshot the published documents into the journal")
    sub.add_parser("experiments", help="list the available experiments")

    run = sub.add_parser("experiment", help="run one experiment")
    run.add_argument("name", choices=sorted(EXPERIMENTS))
    run.add_argument(
        "--yes-side-effects",
        action="store_true",
        help="acknowledge that this experiment queues actions on the server",
    )

    journal = sub.add_parser("journal", help="inspect the journal")
    journal.add_argument("--tail", type=int, default=10)
    journal.add_argument("--verify", action="store_true", help="check the hash chain")
    journal.add_argument("--json", action="store_true")
    return parser


async def _run(args: argparse.Namespace) -> int:
    config = ClientConfig.from_env()
    if args.base_url:
        config = ClientConfig(
            base_url=args.base_url.rstrip("/"),
            token=config.token,
            timeout_s=config.timeout_s,
        )

    journal = ObservationJournal(Path(args.journal))
    snapshot_dir = Path(args.snapshot_dir) if args.snapshot_dir else None

    async with SpaceRaceClient(config) as client:
        context = ProbeContext(
            client=client, journal=journal, snapshot_dir=snapshot_dir
        )

        if args.command == "docs":
            for path in PUBLIC_DOCUMENTS:
                try:
                    observation = await context.read_document(
                        path,
                        belief=f"{path} is part of the published contract.",
                    )
                    print(f"{observation.id}  {observation.summary}")
                except Exception as exc:  # noqa: BLE001 - report and continue
                    print(f"failed: {path}: {exc}", file=sys.stderr)
            return 0

        if args.command == "experiments":
            for name, experiment in sorted(EXPERIMENTS.items()):
                flags = []
                if experiment.needs_token:
                    flags.append("needs-token")
                if experiment.causes_side_effects:
                    flags.append("queues-actions")
                print(f"{name:16} {experiment.description} {' '.join(flags)}".rstrip())
            return 0

        if args.command == "experiment":
            experiment = EXPERIMENTS[args.name]
            if experiment.needs_token and not config.token:
                print(
                    f"experiment {args.name!r} needs a company token "
                    "(set NEW_FRONTIER_TOKEN)",
                    file=sys.stderr,
                )
                return 2
            if experiment.causes_side_effects and not args.yes_side_effects:
                print(
                    f"experiment {args.name!r} queues actions on the server; "
                    "pass --yes-side-effects to run it",
                    file=sys.stderr,
                )
                return 2
            observations = await experiment.run(context)
            for observation in observations:
                print(f"{observation.id}  {observation.summary}")
            return 0

        if args.command == "journal":
            if args.verify:
                problems = journal.verify_chain()
                if problems:
                    print("journal chain is BROKEN:")
                    for problem in problems:
                        print(f"  {problem}")
                    return 1
                print(f"journal chain is intact ({len(journal.read_all())} records)")
                return 0
            records = journal.read_all()[-args.tail :]
            if args.json:
                print(json.dumps([record.to_dict() for record in records], indent=2))
            else:
                for record in records:
                    print(f"{record.id}  {record.ts}  {record.kind:14} {record.summary}")
            return 0

    return 0


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:  # pragma: no cover
        return 130


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
