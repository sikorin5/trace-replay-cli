# trace-replay-cli

Replays failed HTTP traces from a JSONL log with a capped retry budget and prints one summary line per trace.

python -m tracereplay failures.jsonl --max-retries 2

Each input row needs a method, url, headers object, and body string.

The command exits 0 when every trace succeeds within the budget, 1 when any trace still fails, and 2 for malformed input.

Pass --ledger attempts.db to keep per-trace attempt counts in SQLite.
