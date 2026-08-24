from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import TextIO

from .replay import Transport, TraceError, replay_file


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog='tracereplay',
        description='Replay failed HTTP traces from a JSONL log.',
    )
    parser.add_argument('log', type=Path, help='JSONL file containing failed HTTP traces')
    parser.add_argument('--max-retries', type=int, default=2, help='retry budget after the first attempt (default: 2)')
    parser.add_argument('--ledger', type=Path, help='optional SQLite file for recording attempt counts')
    return parser


def main(argv: list[str] | None = None, transport: Transport | None = None, stdout: TextIO | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.max_retries < 0:
        parser.error('--max-retries must be zero or greater')
    stream = stdout or sys.stdout
    try:
        return replay_file(
            args.log,
            max_retries=args.max_retries,
            transport=transport,
            ledger_path=args.ledger,
            write=lambda line: print(line, file=stream),
        )
    except TraceError as exc:
        print(f'tracereplay: {exc}', file=sys.stderr)
        return 2
