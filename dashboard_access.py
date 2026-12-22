"""Access boundary for the printer dashboard. Never trust proxy headers."""

import ipaddress
import os
import secrets
import threading
import time
from collections import defaultdict, deque
from datetime import timedelta
from pathlib import Path

from flask import abort, jsonify, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash


def configure_access(app, read_only_view):
    # Fail closed when launched manually or with incomplete service credentials.
    directory = Path(os.environ["CREDENTIALS_DIRECTORY"])
    secret = (directory / "session").read_bytes()
    password = (directory / "password-hash").read_text().strip()
    if len(secret) < 32 or not password.startswith("scrypt:"):
        raise RuntimeError("Missing or invalid dashboard credentials")
    interface = ipaddress.IPv4Interface(os.environ["DASHBOARD_INTERFACE"])
    if not interface.ip.is_private or interface.network.prefixlen < 16:
        raise ValueError("Choose a private LAN interface")
    hostname = os.environ["DASHBOARD_HOST"]
    names = {str(interface.ip), hostname, hostname+".local", hostname+".fritz.box",
             "localhost", "127.0.0.1"}
    target = f"https://{interface.ip}:5443/"
    app.config.update(
        SECRET_KEY=secret, SESSION_COOKIE_NAME="__Host-printdash",
        SESSION_COOKIE_SECURE=True, SESSION_COOKIE_HTTPONLY=True,
        SESSION_COOKIE_SAMESITE="Strict", SESSION_COOKIE_PATH="/",
        PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
        SESSION_REFRESH_EACH_REQUEST=False, MAX_CONTENT_LENGTH=16384,
        TRUSTED_HOSTS=sorted(names),
    )
    # One Hypercorn worker with threads. Logged-out cookies cannot be replayed.
    lock = threading.Lock()
    sessions = {}
    failures = defaultdict(deque)

    def authenticated():
        sid = session.get("sid")
        with lock:
            return sessions.get(sid, 0) > time.monotonic()

    @app.before_request
    def guard():
        try:
            peer = ipaddress.ip_address(request.remote_addr or "")
        except ValueError:
            abort(403)
        if not (peer == ipaddress.ip_address("127.0.0.1") or peer in interface.network):
            abort(403)
        if not request.is_secure:
            if request.host not in {f"{host}:5000" for host in names}:
                abort(400)
            if request.method in ("GET", "HEAD"):
                if request.endpoint == "index":
                    return read_only_view(target)
                if request.endpoint == "static" and request.view_args["filename"] in {
                    "dashboard.css", "cp1525.svg", "laser.svg", "optra.svg"
                }:
                    return None
            # Only the local CUPS backend may query a plug directly.
            if (str(peer) == "127.0.0.1" and request.host == "127.0.0.1:5000"
                    and request.method == "GET" and request.endpoint == "get_printer_power_details"
                    and request.headers.get("Origin") is None
                    and not request.headers.get("Sec-Fetch-Site")
                    and not any(k.lower().startswith(("forwarded", "x-forwarded-")) for k in request.headers.keys())):
                return None
            abort(403)
        if request.host not in {f"{host}:5443" for host in names}:
            abort(400)
        if request.endpoint == "static" and request.view_args.get("filename") == "dashboard.css":
            return None
        if request.endpoint != "login" and not authenticated():
            if request.endpoint == "index" and request.method in ("GET", "HEAD"):
                return redirect(url_for("login"), 303)
            return jsonify(error="Please sign in again."), 401
        if request.method not in ("GET", "HEAD"):
            if request.method != "POST" or request.headers.get("Origin") != request.host_url.rstrip("/"):
                abort(403)
            supplied = (request.form.get("csrf") if request.endpoint in ("login", "logout")
                        else request.headers.get("X-CSRF-Token"))
            expected = session.get("csrf")
            if not (supplied and expected and supplied.isascii() and secrets.compare_digest(supplied, expected)):
                abort(403)

    @app.after_request
    def security(response):
        response.headers.update({
            "Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff",
            "Referrer-Policy": "same-origin",
            "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
        })
        policy = "default-src 'none'; base-uri 'none'; object-src 'none'; "
        if request.is_secure:
            policy += ("script-src 'self'; style-src 'self'; img-src 'self'; "
                       "connect-src 'self'; frame-ancestors 'none'; form-action 'self'")
            response.headers["X-Frame-Options"] = "DENY"
        else:
            policy += "style-src 'self'; img-src 'self'; "
            policy += f"frame-ancestors http://{interface.ip}:8123 http://{hostname}.local:8123 http://homeassistant.local:8123; form-action 'none'"
        response.headers["Content-Security-Policy"] = policy
        return response

    @app.route("/login", methods=["GET", "POST"])
    def login():
        if authenticated():
            return redirect(url_for("index"), 303)
        if request.method == "GET":
            session.setdefault("csrf", secrets.token_urlsafe(32))
            return render_template("login.html")
        now = time.monotonic()
        peer = request.remote_addr
        with lock:
            # Reserve an attempt before the expensive password check.
            for queue in (failures[peer], failures["*"]):
                while queue and queue[0] <= now - 300:
                    queue.popleft()
            if len(failures[peer]) >= 6 or len(failures["*"]) >= 20:
                return render_template("login.html", error="Please try again in five minutes."), 429
            failures[peer].append(now)
            failures["*"].append(now)
        supplied = request.form.get("password", "")
        if not supplied or len(supplied) > 256 or not check_password_hash(password, supplied):
            return render_template("login.html", error="That password didn't match."), 401
        sid = secrets.token_urlsafe(32)
        with lock:
            failures.pop(peer, None)
            failures["*"].remove(now)
            for key, expiry in list(sessions.items()):
                if expiry <= now:
                    del sessions[key]
            sessions[sid] = now + app.permanent_session_lifetime.total_seconds()
        session.clear()
        session.permanent = True
        session.update(sid=sid, csrf=secrets.token_urlsafe(32))
        return redirect(url_for("index"), 303)

    @app.post("/logout")
    def logout():
        with lock:
            sessions.pop(session.get("sid"), None)
        session.clear()
        return redirect(url_for("login"), 303)
