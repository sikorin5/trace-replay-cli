'''Replay failed HTTP traces from JSONL logs with capped retries.'''

from __future__ import annotations

import json
import sqlite3
import urllib.error
import urllib.request
from contextlib import nullcontext
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterator, Mapping


class TraceError(ValueError):
    '''Raised when a JSONL trace row is missing required fields.'''


@dataclass(frozen=True)
class Trace:
    method: str
    url: str
    headers: dict[str, str]
    body: str

    @property
    def fingerprint(self) -> str:
        return f'{self.method}\n{self.url}\n{self.body}'


@dataclass(frozen=True)
class Attempt:
    number: int
    status: int | None
    error: str | None

    @property
    def ok(self) -> bool:
        return self.status is not None and 200 <= self.status < 300


@dataclass(frozen=True)
class ReplayResult:
    trace: Trace
    attempts: tuple[Attempt, ...]

    @property
    def ok(self) -> bool:
        return bool(self.attempts and self.attempts[-1].ok)


Transport = Callable[[str, str, Mapping[str, str], str], int]


def parse_trace(row: Mapping[str, object]) -> Trace:
    method = str(row.get('method', 'GET')).upper()
    url = row.get('url')
    if not isinstance(url, str) or not url.startswith(('http://', 'https://')):
        raise TraceError('trace row needs an http or https url')
    headers_raw = row.get('headers', {})
    if not isinstance(headers_raw, dict):
        raise TraceError('headers must be an object')
    headers = {}
    for key, value in headers_raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            raise TraceError('header names and values must be strings')
        headers[key] = value
    body_raw = row.get('body', '')
    if not isinstance(body_raw, str):
        raise TraceError('body must be a string')
    return Trace(method=method, url=url, headers=headers, body=body_raw)


def load_traces(path: str | Path) -> Iterator[Trace]:
    source = Path(path)
    with source.open('r', encoding='utf-8') as handle:
        for line_number, line in enumerate(handle, start=1):
            text = line.strip()
            if not text:
                continue
            try:
                row = json.loads(text)
            except json.JSONDecodeError as exc:
                raise TraceError(f'line {line_number}: invalid json: {exc.msg}') from exc
            if not isinstance(row, dict):
                raise TraceError(f'line {line_number}: expected a json object')
            try:
                yield parse_trace(row)
            except TraceError as exc:
                raise TraceError(f'line {line_number}: {exc}') from exc


def http_transport(method: str, url: str, headers: Mapping[str, str], body: str) -> int:
    data = body.encode('utf-8') if body else None
    request = urllib.request.Request(url, data=data, headers=dict(headers), method=method)
    try:
        with urllib.request.urlopen(request) as response:
            response.read(1024)
            return response.status
    except urllib.error.HTTPError as exc:
        return exc.code


def replay_trace(trace: Trace, max_retries: int, transport: Transport) -> ReplayResult:
    if max_retries < 0:
        raise ValueError('max_retries must be zero or greater')
    attempts = []
    for index in range(max_retries + 1):
        try:
            status = transport(trace.method, trace.url, trace.headers, trace.body)
        except Exception as exc:
            attempts.append(Attempt(number=index + 1, status=None, error=exc.__class__.__name__))
            continue
        attempt = Attempt(number=index + 1, status=status, error=None)
        attempts.append(attempt)
        if attempt.ok:
            break
    return ReplayResult(trace=trace, attempts=tuple(attempts))


class Ledger:
    def __init__(self, path: str | Path) -> None:
        self.path = str(path)
        self.connection: sqlite3.Connection | None = None

    def __enter__(self) -> 'Ledger':
        self.connection = sqlite3.connect(self.path)
        self.connection.execute(
            'CREATE TABLE IF NOT EXISTS replay_attempts ('
            'fingerprint TEXT PRIMARY KEY, '
            'attempts INTEGER NOT NULL, '
            'last_status INTEGER, '
            'ok INTEGER NOT NULL)'
        )
        return self

    def __exit__(self, exc_type, exc, traceback) -> bool:
        if self.connection is not None:
            self.connection.close()
        return False

    def record(self, result: ReplayResult) -> None:
        if self.connection is None:
            raise RuntimeError('ledger is not open')
        last = result.attempts[-1] if result.attempts else None
        self.connection.execute(
            'INSERT INTO replay_attempts (fingerprint, attempts, last_status, ok) '
            'VALUES (?, ?, ?, ?) '
            'ON CONFLICT(fingerprint) DO UPDATE SET '
            'attempts = excluded.attempts, '
            'last_status = excluded.last_status, '
            'ok = excluded.ok',
            (
                result.trace.fingerprint,
                len(result.attempts),
                last.status if last else None,
                int(result.ok),
            ),
        )
        self.connection.commit()


def replay_file(
    path: str | Path,
    max_retries: int = 2,
    transport: Transport | None = None,
    ledger_path: str | Path | None = None,
    write: Callable[[str], None] = print,
) -> int:
    sender = transport or http_transport
    results = []
    ledger_context = nullcontext(None) if ledger_path is None else Ledger(ledger_path)
    with ledger_context as ledger:
        for trace in load_traces(path):
            result = replay_trace(trace, max_retries, sender)
            results.append(result)
            write(f'{trace.method} {trace.url} attempts={len(result.attempts)} ok={str(result.ok).lower()}')
            if ledger is not None:
                ledger.record(result)
    return 0 if all(result.ok for result in results) else 1
