#!/usr/bin/python3
"""CUPS PDF filter, two-pass backend handoff, and local reload control."""

import json
import os
from pathlib import Path
import secrets
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import tempfile

COLOR = "HP_LaserJet_CP1525N"
MONO = "HP_Laserjet_2100TN"
DRIVERS = {
    COLOR: ("pdftops", "hpps", "application/vnd.cups-postscript", "Tray2"),
    # This hpcups PPD maps Lower to PCL source 4 (2100 Tray 1).
    # Its MPTray choice actually emits source 1, the bottom cassette.
    MONO: ("gstoraster", "hpcups", "application/vnd.cups-raster", "Lower"),
}
FILTERS = Path("/usr/lib/cups/filter")
RUNTIME = Path("/run/printserver-duplex")
MAGIC = b"PRINTSERVER/1 "


def binding(options):
    fields = {}
    for arg in shlex.split(options):
        key, _, value = arg.lower().partition("=")
        fields[key] = value
    sides = fields.get("sides")
    if sides:
        return {"two-sided-long-edge": "long", "two-sided-short-edge": "short"}.get(sides)
    return {"duplexnotumble": "long", "duplextumble": "short"}.get(fields.get("duplex"))


def simplex_options(options, tray=None, *, laid_out=False):
    """Keep printer options, replacing only options owned by this pass."""
    drop = {"sides", "duplex", "copies", "outputorder", "output-order", "cupsmanualcopies"}
    if laid_out:
        # qpdf removes the pdftopdf header that normally tells pdftops to
        # skip these options. Applying page-ranges twice can lose the backs.
        drop.update({
            "page-ranges", "page-set", "number-up", "number-up-layout", "page-border",
            "page-label", "orientation-requested", "landscape", "fit-to-page", "fitplot",
            "mirror", "mirrorprint", "position", "natural-scaling", "scaling", "crop-to-fit",
            "print-scaling", "booklet", "collate", "multiple-document-handling",
        })
    if tray:
        drop.update(("inputslot", "media-source"))
    args = []
    for arg in shlex.split(options):
        key, sep, value = arg.partition("=")
        if key.lower() in drop:
            continue
        if key.lower() == "media" and tray:
            value = value.split(",")[0]
        if sep:
            # CUPS uses backslash escapes inside option values.
            value = value.replace("\\", "\\\\").replace(" ", "\\ ").replace('"', '\\"').replace("'", "\\'")
        args.append(key + sep + value)
    args.extend(("sides=one-sided", "Duplex=None", "outputorder=normal"))
    if tray:
        args.append("InputSlot=" + tray)
    return " ".join(args)


def run_driver(queue, args, source, output):
    """Render a laid-out PDF through the two native stages of the installed HP driver."""
    converter, driver, mime, _ = DRIVERS[queue]
    env = dict(os.environ, CONTENT_TYPE="application/pdf", FINAL_CONTENT_TYPE=mime)
    with subprocess.Popen([FILTERS / converter, *args], env=env, stdin=source,
                          stdout=subprocess.PIPE) as convert:
        try:
            subprocess.run([FILTERS / driver, *args], env=env, stdin=convert.stdout,
                           stdout=output, check=True)
        finally:
            convert.stdout.close()
        if convert.wait():
            raise RuntimeError(f"{converter} failed")


def split_pdf(pdf, pages, directory):
    """Face-down output has the last odd page on top. Feed its matching back first."""
    for side, selection in (("front", "1-z:odd"), ("back", f"{pages - pages % 2}-1:odd")):
        if side == "back" and pages == 1:
            break
        target = directory / (side + ".pdf")
        subprocess.run(["/usr/bin/qpdf", "--warning-exit-0", pdf, "--pages", ".",
                        selection, "--", target], check=True)
        yield target


def filter_pdf(queue, args, source, output, directory):
    edge = binding(args[4])
    args = list(args)
    if edge:
        args[3] = "1"  # repeat whole pairs of passes in the backend
        args[4] = simplex_options(args[4])
    # Apply scaling, n-up and page ranges once, before deciding sheet parity.
    layout = directory / "layout.pdf"
    env = dict(os.environ, CONTENT_TYPE="application/pdf", FINAL_CONTENT_TYPE=DRIVERS[queue][2])
    with layout.open("wb") as stream:
        subprocess.run([FILTERS / "pdftopdf", *args], stdin=source, stdout=stream,
                       env=env, check=True)
    if not edge:
        with layout.open("rb") as pdf:
            run_driver(queue, args, pdf, output)
        return

    pages = int(subprocess.check_output(["/usr/bin/qpdf", "--show-npages", layout]))
    if pages < 1:
        raise ValueError("No pages selected")
    args[4] = simplex_options(args[4], laid_out=True)
    streams = []
    for index, pdf in enumerate(split_pdf(layout, pages, directory)):
        if index:
            args[4] = simplex_options(args[4], DRIVERS[queue][3])
        data = pdf.with_suffix(".prn")
        with pdf.open("rb") as src, data.open("wb") as dst:
            run_driver(queue, args, src, dst)
        if not data.stat().st_size:
            raise RuntimeError("Empty HP driver output")
        streams.append(data)

    # Deliver only complete, successfully rendered passes. Never send this header to USB.
    lengths = [p.stat().st_size for p in streams]
    output.write(MAGIC + json.dumps([pages, *lengths]).encode() + b"\n")
    for data in streams:
        with data.open("rb") as src:
            shutil.copyfileobj(src, output)


def receive(source, directory):
    header = source.readline(128)
    if not header.startswith(MAGIC) or not header.endswith(b"\n"):
        raise ValueError("Expected a filtered PDF for manual duplex")
    pages, *lengths = json.loads(header[len(MAGIC):])
    if not isinstance(pages, int) or pages < 1 or len(lengths) != (1 if pages == 1 else 2):
        raise ValueError("Invalid duplex pass count")
    streams = []
    for length in lengths:
        if not isinstance(length, int) or length <= 0:
            raise ValueError("Invalid duplex pass length")
        path = directory / str(len(streams))
        with path.open("wb") as f:
            while length:
                chunk = source.read(min(length, 256 * 1024))
                if not chunk:
                    raise ValueError("Truncated duplex data")
                f.write(chunk)
                length -= len(chunk)
        streams.append(path)
    if source.read(1):
        raise ValueError("Multiple documents in one duplex job are unsupported")
    return pages, streams


def socket_path(queue):
    if queue not in DRIVERS:
        raise ValueError("Unknown manual duplex queue")
    return str(RUNTIME / (queue + ".sock"))


def exchange(queue, command="status"):
    """Read or release a live backend. No saved approval survives a job or reboot."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as client:
        client.settimeout(1)
        try:
            client.connect(socket_path(queue))
            client.sendall(command.encode())
            return json.loads(client.recv(2048) or b"null")
        except OSError:
            return None


def wait_for_reload(queue, job_id, pages, edge, copy, copies):
    token = secrets.token_hex(16)
    state = dict(job_id=job_id, pages=pages, binding=edge, copy=copy, copies=copies, token=token)
    path = Path(socket_path(queue))
    with socket.socket(socket.AF_UNIX, socket.SOCK_SEQPACKET) as listener:
        path.unlink(missing_ok=True)
        listener.bind(str(path))
        try:
            path.chmod(0o660)  # setgid runtime directory shares control with lpadmin
            listener.listen(4)
            print("INFO: Reload sheets and continue on the print server dashboard", file=sys.stderr)
            while True:
                conn, _ = listener.accept()
                with conn:
                    conn.settimeout(1)
                    try:
                        request = conn.recv(128)
                        if request == f"continue {job_id} {token}".encode():
                            conn.sendall(b"true")
                            return
                        conn.sendall(json.dumps(state).encode() if request == b"status" else b"false")
                    except OSError:
                        continue
        finally:
            path.unlink(missing_ok=True)


def print_passes(queue, args, source, send):
    """Retain this job and its CUPS queue slot until both USB transfers finish."""
    job_id, _, _, count, options = args
    edge = binding(options)
    copies = int(count)
    if not edge or not job_id.isdecimal() or copies < 1:
        raise ValueError("Invalid duplex job")
    with tempfile.TemporaryDirectory(prefix="hp-passes-") as tmp:
        pages, streams = receive(source, Path(tmp))
        for copy in range(1, copies + 1):
            for index, data in enumerate(streams):
                if index:
                    wait_for_reload(queue, job_id, pages, edge, copy, copies)
                tray = DRIVERS[queue][3] if index else None
                with data.open("rb") as f:
                    status = send(f, [*args[:3], "1", simplex_options(options, tray)])
                if status:
                    # ErrorPolicy retry-job would otherwise reprint the fronts.
                    raise RuntimeError(f"USB transfer failed on pass {index + 1} (exit {status})")


def terminate(signum, frame):
    raise SystemExit(0)


if __name__ == "__main__":
    signal.signal(signal.SIGTERM, terminate)
    with tempfile.TemporaryDirectory(prefix="hp-render-") as tmp:
        source = open(sys.argv[6], "rb") if len(sys.argv) > 6 else sys.stdin.buffer
        with source:
            filter_pdf(os.environ["PRINTER"], sys.argv[1:6], source, sys.stdout.buffer, Path(tmp))
