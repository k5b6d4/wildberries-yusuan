"""Opt-in local server for phase-2 read-only WB API dispatching.

This job is deliberately not referenced by either existing supervisor. Running
it requires an explicit state database path and an explicit later activation of
``WB_API_DISPATCHER_READS`` in the client processes.
"""

from __future__ import annotations

import argparse
from datetime import datetime
from pathlib import Path
import threading
from zoneinfo import ZoneInfo

from wb.core.runtime import write_heartbeat
from wb.core.wb_api_client import _direct_request_json
from wb.core.wb_api_dispatcher_server import create_local_read_dispatcher


def direct_read_transport(method: str, url: str, token: str, body: dict | None) -> object:
    """Make one read attempt; retry policy belongs to the dispatcher."""

    return _direct_request_json(method, url, token, body, tries=1)


def main() -> None:
    parser = argparse.ArgumentParser(description="Run the local WB read dispatcher.")
    parser.add_argument("--state-db", required=True, help="Dedicated dispatcher SQLite state path")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback address to bind")
    parser.add_argument("--port", type=int, default=8879, help="Loopback port to bind")
    parser.add_argument("--min-interval-seconds", type=float, default=3.0)
    parser.add_argument("--fullstats-min-interval-seconds", type=float, default=60.0)
    parser.add_argument("--fullstats-429-cooldown-seconds", type=float, default=60.0)
    args = parser.parse_args()

    if args.host not in {"127.0.0.1", "::1", "localhost"}:
        raise SystemExit("Dispatcher must bind to a loopback host.")
    root = Path(__file__).resolve().parents[2]
    server = create_local_read_dispatcher(
        (args.host, args.port),
        Path(args.state_db),
        root,
        direct_read_transport,
        min_interval_seconds=args.min_interval_seconds,
        fullstats_min_interval_seconds=args.fullstats_min_interval_seconds,
        fullstats_429_cooldown_seconds=args.fullstats_429_cooldown_seconds,
    )
    heartbeat_stop = threading.Event()

    def heartbeat_loop() -> None:
        timezone = ZoneInfo("Europe/Moscow")
        while not heartbeat_stop.is_set():
            write_heartbeat(root, datetime.now(timezone), "wb_api_dispatcher.heartbeat")
            heartbeat_stop.wait(10)

    heartbeat_thread = threading.Thread(target=heartbeat_loop, name="wb-api-dispatcher-heartbeat", daemon=True)
    heartbeat_thread.start()
    print(f"WB read dispatcher listening on {args.host}:{args.port}")
    try:
        server.serve_forever()
    finally:
        heartbeat_stop.set()
        heartbeat_thread.join(timeout=2)
        server.shutdown()
        server.server_close()
        server.dispatcher.store.close()


if __name__ == "__main__":
    main()
