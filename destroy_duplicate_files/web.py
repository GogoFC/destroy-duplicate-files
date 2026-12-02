"""An optional, foreground browser interface for the Linux scanner."""

from __future__ import annotations

import argparse
import json
import logging
import secrets
import sys
from dataclasses import dataclass, replace
from threading import Lock, Thread
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .scanner import ScanProgress, ScanResult


@dataclass(frozen=True)
class ScanState:
    left: str = ""
    right: str = ""
    include_hidden: bool = False
    running: bool = False
    progress: ScanProgress | None = None
    result: ScanResult | None = None
    error: str = ""


def create_app(password: str):
    from flask import Flask, abort, jsonify, redirect, render_template, request, url_for

    from .scanner import ScanFilters, scan

    app = Flask(__name__)
    app.config.update(TRUSTED_HOSTS=["127.0.0.1"], MAX_CONTENT_LENGTH=16_384)
    form_token = secrets.token_urlsafe(24)
    lock = Lock()
    state = ScanState()

    def update(**changes):
        nonlocal state
        with lock:
            state = replace(state, **changes)

    def run_scan(left, right, include_hidden):
        try:
            result = scan(left, right or None, filters=ScanFilters(include_hidden=include_hidden),
                          progress=lambda progress: update(progress=progress))
        except (OSError, ValueError, RuntimeError) as error:
            update(error=str(error), running=False)
        except Exception:
            app.logger.exception("Browser scan failed")
            update(error="Scan failed. See the app output for details.", running=False)
        else:
            update(result=result, running=False)

    @app.before_request
    def authorize():
        credentials = request.authorization
        if (credentials is None or credentials.type != "basic" or credentials.username != "ddf"
                or not secrets.compare_digest((credentials.password or "").encode("utf-8"), password.encode("utf-8"))):
            return "Enter the credentials shown by Destroy Duplicate Files.", 401, {
                "WWW-Authenticate": 'Basic realm="Destroy Duplicate Files", charset="UTF-8"',
            }

    @app.after_request
    def set_headers(response):
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'nonce-" + request.environ.get("ddf.nonce", "") + "'; "
            "style-src 'unsafe-inline'; connect-src 'self'; form-action 'self'; frame-ancestors 'none'; base-uri 'none'"
        )
        return response

    @app.template_filter("display")
    def display(value):
        return str(value).encode("utf-8", "backslashreplace").decode("utf-8")

    @app.get("/")
    def home():
        with lock:
            current = state
        nonce = request.environ["ddf.nonce"] = secrets.token_urlsafe(18)
        page = max(1, request.args.get("page", 1, type=int))
        group_count = len(current.result.groups) if current.result else 0
        pages = max(1, (group_count + 49) // 50)
        page = min(page, pages)
        groups = current.result.groups[(page - 1) * 50:page * 50] if current.result else ()
        return render_template("web_scan.html", scan=current, groups=groups, group_count=group_count,
                               page=page, pages=pages, form_token=form_token, nonce=nonce)

    @app.post("/scan")
    def start_scan():
        nonlocal state
        if not secrets.compare_digest(request.form.get("token", "").encode("utf-8"), form_token.encode("utf-8")):
            abort(403)
        left, right = request.form.get("left", ""), request.form.get("right", "")
        if not left.strip() or "\0" in left or "\0" in right:
            abort(400, "Enter a valid path to the first folder.")
        include_hidden = request.form.get("include_hidden") == "yes"
        with lock:
            if not state.running:
                state = ScanState(left, right, include_hidden, running=True)
                try:
                    Thread(target=run_scan, args=(left, right, include_hidden), daemon=True).start()
                except RuntimeError as error:
                    state = replace(state, running=False, error=str(error))
        return redirect(url_for("home"), code=303)

    @app.get("/status")
    def status():
        with lock:
            current = state
        progress = current.progress
        return jsonify(
            running=current.running,
            stage=progress.stage if progress else "Starting scan",
            completed=progress.completed if progress else 0,
            total=progress.total if progress else None,
            unit=progress.unit if progress else "",
            remaining=round(progress.remaining) if progress and progress.remaining is not None else None,
        )

    return app


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="destroy-duplicate-files --web", description=__doc__)
    parser.add_argument("--port", type=int, default=8765, help="local browser port (default: 8765)")
    parser.add_argument("--connection-json", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if not sys.platform.startswith("linux"):
        parser.error("The browser interface currently supports Linux.")
    if not 1 <= args.port <= 65535:
        parser.error("The port must be between 1 and 65535.")

    try:
        from waitress import create_server

        password = secrets.token_urlsafe(18)
        server = create_server(create_app(password), host="127.0.0.1", port=args.port,
                               max_request_body_size=16_384)
    except ModuleNotFoundError as error:
        print(f"Web UI dependency missing ({error.name}). Install the [web] extra or the Ubuntu "
              "python3-flask and python3-waitress packages.", file=sys.stderr)
        return 2
    except OSError as error:
        print(f"Could not start the Web UI on port {args.port}. {error}", file=sys.stderr)
        return 2

    url = f"http://127.0.0.1:{args.port}/"
    if args.connection_json:
        print(json.dumps({"url": url, "username": "ddf", "password": password}), flush=True)
    else:
        print(f"Web UI: {url}\nUsername: ddf\nPassword: {password}\nPress Ctrl+C to stop.", flush=True)
    logging.basicConfig()
    try:
        server.run()
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
