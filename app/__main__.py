"""Entry point: ``python -m app [--host 127.0.0.1] [--port 8765] [--token TOKEN]``.

Prints one machine readable line to stdout when ready:
    GOC_BACKEND_READY {"url": "http://127.0.0.1:PORT", "token": "..."}
The Tauri shell reads that line to configure the webview.
"""
from __future__ import annotations

import argparse
import json
import logging
import secrets
import signal
import sys
import threading
import time

from . import APP_NAME, __version__


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m app", description=f"{APP_NAME} backend")
    p.add_argument("--host", default="127.0.0.1", help="bind address (default 127.0.0.1)")
    p.add_argument("--port", type=int, default=8765, help="port (0 = random free port)")
    p.add_argument("--token", default=None, help="API token (default: random unless --no-auth)")
    p.add_argument("--no-auth", action="store_true", help="disable API token (localhost only)")
    p.add_argument("--simulate", action="store_true", help="use simulated game state + dry-run input")
    p.add_argument("--dry-run", action="store_true", help="do not send real OS input")
    p.add_argument("--root", default=None, help="project root directory")
    p.add_argument("--no-console-log", action="store_true", help="do not log to console")
    p.add_argument("--log-level", default="INFO", help="DEBUG/INFO/WARNING/ERROR")
    p.add_argument("--parent-pid", type=int, default=0,
                   help="exit automatically when this parent process (Tauri shell) dies")
    p.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    level = getattr(logging, str(args.log_level).upper(), logging.INFO)
    token = "" if args.no_auth else (args.token if args.token is not None else secrets.token_urlsafe(18))

    service = None
    server = None
    try:
        from .api.server import ApiServer
        from .services.application import ApplicationService

        service = ApplicationService(root=args.root, simulate=args.simulate,
                                     dry_run=args.dry_run, log_level=level,
                                     console_log=not args.no_console_log)
        if not args.simulate:
            try:
                from .winapi.instances import cleanup_stale_backends
                cleanup_stale_backends(service.log)
            except Exception as exc:  # noqa: BLE001
                service.log.debug("Stale backend cleanup skipped: %s", exc)
        service.start()
        server = ApiServer(service, host=args.host, port=args.port, token=token)
        server.start_background()
        ready = {
            "url": server.url, "token": token, "simulate": bool(service.simulate),
            "dry_run": bool(service.dry_run), "version": __version__, "pid": __import__("os").getpid(),
        }
        # Machine readable line consumed by the Tauri shell
        print("GOC_BACKEND_READY " + json.dumps(ready, ensure_ascii=False), flush=True)

        stop_event = threading.Event()

        def _handle_signal(signum, frame):  # noqa: ANN001
            stop_event.set()

        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                signal.signal(sig, _handle_signal)
            except Exception:
                pass

        from .winapi import user32 as u
        parent_pid = int(args.parent_pid or 0)
        while not stop_event.is_set():
            if server._thread is not None and not server._thread.is_alive():
                break
            if parent_pid and not u.process_alive(parent_pid):
                # The Tauri shell was closed/killed (e.g. during a dev
                # rebuild).  Exit instead of lingering as an orphan backend
                # that keeps global hotkeys registered.
                logging.getLogger("goc.main").info(
                    "Parent process %d exited, shutting down backend", parent_pid)
                break
            stop_event.wait(0.5)
        return 0
    except KeyboardInterrupt:
        return 0
    except Exception as exc:  # noqa: BLE001
        print(f"GOC_BACKEND_ERROR {type(exc).__name__}: {exc}", file=sys.stderr, flush=True)
        return 1
    finally:
        if service is not None:
            try:
                service.shutdown()
            except Exception:
                pass
        if server is not None:
            try:
                server.shutdown()
            except Exception:
                pass


if __name__ == "__main__":
    raise SystemExit(main())
