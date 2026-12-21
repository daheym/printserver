#!/usr/bin/env python3
import asyncio
import datetime
import glob
import gzip
import json
import os
import subprocess
import sys
import time
from flask import Flask, jsonify, request, render_template
from kasa import Discover

# Add parent directory to path for config import
sys.path.append(os.path.dirname(os.path.dirname(__file__)))
import manual_duplex as duplex
from config import PRINTERS, PRINTER_WARMUP_SECONDS, TAPO_EMAIL, TAPO_PASSWORD
from runtime_config import (
    disable_auto_off as disable_auto_off_config,
    disable_auto_off_for_job,
    enable_auto_off as enable_auto_off_config,
    get_auto_off_disable_duration,
    get_auto_off_disable_users,
    get_turn_off_delay,
    has_auto_off_triggered_job,
    is_auto_off_disabled,
    load_runtime_config,
    set_turn_off_delay,
    set_auto_off_disable_users,
)

app = Flask(__name__)

# Global state (in a real app, use a database or proper state management)
global_state = {
    'plug_status': {},
    'last_job_time': {},
    'last_update': 0
}

def format_duration_label(seconds):
    """Return a short human-readable duration label for the UI."""
    seconds = max(1, int(seconds))
    if seconds % 3600 == 0:
        hours = seconds // 3600
        return f"{hours} hour" if hours == 1 else f"{hours} hours"
    if seconds % 60 == 0:
        minutes = seconds // 60
        return f"{minutes} minute" if minutes == 1 else f"{minutes} minutes"
    return f"{seconds} seconds"

def cups_queue_has_jobs(printer_name):
    """Check if there are jobs in a CUPS printer queue"""
    result = subprocess.run(
        ["lpstat", "-o", printer_name], capture_output=True, text=True
    )
    return bool(result.stdout.strip())

def parse_printer_job(printer_job):
    """Split a CUPS printer-job string into printer name and job id."""
    if '-' not in printer_job:
        return None, None
    return printer_job.rsplit('-', 1)


def normalize_username(username):
    """Normalize usernames for config matching."""
    return str(username).strip().lower()


def format_job_size(num_bytes):
    """Convert a raw byte count into a human-readable size string."""
    try:
        size = int(num_bytes)
    except (TypeError, ValueError):
        return None

    units = ["bytes", "KB", "MB", "GB", "TB"]
    value = float(size)

    for unit in units:
        if unit == "bytes":
            if size == 1:
                return "1 byte"
            if size < 1024:
                return f"{size} bytes"
        elif value < 1024 or unit == units[-1]:
            return f"{value:.1f} {unit}"

        value /= 1024

    return f"{size} bytes"


def get_completed_job_page_counts(job_keys):
    """Read CUPS page logs and count printed pages for the requested jobs."""
    page_counts = {key: 0 for key in job_keys}
    page_log_paths = sorted(glob.glob("/var/log/cups/page_log*"))

    for path in page_log_paths:
        try:
            opener = gzip.open if path.endswith(".gz") else open
            with opener(path, "rt", encoding="utf-8", errors="replace") as handle:
                for line in handle:
                    parts = line.strip().split()
                    if len(parts) < 3:
                        continue

                    key = (parts[0], parts[2])
                    if key in page_counts:
                        page_counts[key] += 1
        except OSError:
            continue

    return page_counts

def get_pending_jobs():
    """Get detailed information about all pending print jobs"""
    jobs = []
    try:
        # Get all jobs from all printers
        result = subprocess.run(
            ["lpstat", "-o"], capture_output=True, text=True
        )

        if result.stdout.strip():
            lines = result.stdout.strip().split('\n')
            for line in lines:
                # Parse lpstat output format: printer-jobid user date time file
                parts = line.split()
                if len(parts) >= 4:
                    printer_name, job_id = parse_printer_job(parts[0])
                    if printer_name and job_id:
                        user = parts[1]
                        # Combine remaining parts for file name
                        file_info = ' '.join(parts[3:]) if len(parts) > 3 else 'Unknown'

                        jobs.append({
                            'printer': printer_name,
                            'job_id': job_id,
                            'user': user,
                            'file': file_info,
                            'status': 'pending'
                        })
    except Exception as e:
        print(f"Error getting pending jobs: {e}")

    return jobs

def get_recent_completed_jobs(limit=3):
    """Get the most recent completed CUPS print jobs."""
    jobs = []
    try:
        result = subprocess.run(
            ["lpstat", "-W", "completed", "-o"], capture_output=True, text=True
        )

        if result.stdout.strip():
            lines = result.stdout.strip().split('\n')
            for line in lines[:limit]:
                parts = line.split()
                if len(parts) >= 7:
                    printer_name, job_id = parse_printer_job(parts[0])
                    if printer_name and job_id:
                        jobs.append({
                            'printer': printer_name,
                            'job_id': job_id,
                            'user': parts[1],
                            'size': format_job_size(parts[2]),
                            'completed_at': ' '.join(parts[3:])
                        })

            if jobs:
                page_counts = get_completed_job_page_counts({
                    (job['printer'], job['job_id']) for job in jobs
                })

                for job in jobs:
                    pages = page_counts.get((job['printer'], job['job_id']))
                    if pages:
                        job['pages'] = pages
    except Exception as e:
        print(f"Error getting completed jobs: {e}")

    return jobs


def find_matching_auto_off_job(jobs, allowed_users):
    """Return the first job that should trigger the auto-off override."""
    if not allowed_users:
        return None

    allowed = {normalize_username(user) for user in allowed_users if str(user).strip()}
    if not allowed:
        return None

    for job in jobs:
        username = normalize_username(job.get('user', ''))
        if username in allowed:
            return job

    return None


def maybe_disable_auto_off_for_allowed_users(pending_jobs=None, recent_jobs=None):
    """Disable auto-off once for newly seen jobs from configured users."""
    allowed_users = get_auto_off_disable_users()
    if not allowed_users:
        return None

    if pending_jobs is None:
        pending_jobs = get_pending_jobs()

    matching_job = find_matching_auto_off_job(pending_jobs, allowed_users)
    if matching_job is None:
        if recent_jobs is None:
            recent_jobs = get_recent_completed_jobs(limit=10)
        matching_job = find_matching_auto_off_job(recent_jobs, allowed_users)

    if matching_job is None:
        return None

    job_signature = (
        f"{matching_job.get('printer', '')}-"
        f"{matching_job.get('job_id', '')}-"
        f"{normalize_username(matching_job.get('user', ''))}"
    )

    try:
        if has_auto_off_triggered_job(job_signature):
            return None
        disable_auto_off_for_job(job_signature)
        return matching_job
    except ValueError:
        return None
    except Exception as e:
        print(f"Error auto-disabling auto-off for user job {job_signature}: {e}")
        return None

def get_printer_countdowns():
    """Get countdown information directly from journalctl logs"""
    countdowns = {}
    try:
        # Get recent logs from the cups-tapo service
        result = subprocess.run(
            ["sudo", "journalctl", "-u", "cups-tapo", "--no-pager", "-n", "100"],
            capture_output=True, text=True
        )

        if result.stdout.strip():
            lines = result.stdout.strip().split('\n')
            # Process lines in reverse order (most recent first)
            for line in reversed(lines):
                # Look for countdown messages: "[time] printer: No jobs, turning off in X seconds"
                if "No jobs, turning off in" in line and "seconds" in line:
                    # Parse the log format: "Dec 30 11:57:02 raspberrypi python3[282251]: [11:57:02] HP_Laserjet_2100TN: No jobs, turning off in 113 seconds"
                    # Find the second timestamp bracket
                    first_bracket_end = line.find(']')
                    if first_bracket_end > 0:
                        second_bracket_start = line.find('[', first_bracket_end)
                        if second_bracket_start > 0:
                            second_bracket_end = line.find(']', second_bracket_start)
                            if second_bracket_end > 0:
                                after_second_timestamp = line[second_bracket_end + 1:].strip()
                                # Now find the printer name before the first colon
                                colon_pos = after_second_timestamp.find(':')
                                if colon_pos > 0:
                                    printer_name = after_second_timestamp[:colon_pos].strip()

                                    # Find the countdown value
                                    countdown_part = "turning off in"
                                    countdown_start = line.find(countdown_part)
                                    if countdown_start > 0:
                                        after_countdown = line[countdown_start + len(countdown_part):]
                                        seconds_part = after_countdown.split()[0]
                                        try:
                                            countdown_seconds = int(seconds_part)
                                            # Only use this if we haven't seen this printer before (most recent)
                                            if printer_name not in countdowns:
                                                countdowns[printer_name] = countdown_seconds
                                        except ValueError:
                                            pass

    except Exception as e:
        print(f"Error getting countdowns from journalctl: {e}")

    return countdowns

async def get_plug_status(ip):
    """Get plug status asynchronously"""
    try:
        plug = await Discover.discover_single(ip, username=TAPO_EMAIL, password=TAPO_PASSWORD)
        await plug.update()
        status = plug.is_on
        if hasattr(plug, 'protocol') and hasattr(plug.protocol, 'close'):
            await plug.protocol.close()
        return status
    except Exception as e:
        print(f"Error getting plug status for {ip}: {e}")
        return False

async def control_plug(ip, action):
    """Control plug (on/off)"""
    try:
        plug = await Discover.discover_single(ip, username=TAPO_EMAIL, password=TAPO_PASSWORD)
        await plug.update()
        if action == 'on' and not plug.is_on:
            await plug.turn_on()
        elif action == 'off' and plug.is_on:
            await plug.turn_off()
        if hasattr(plug, 'protocol') and hasattr(plug.protocol, 'close'):
            await plug.protocol.close()
        return True
    except Exception as e:
        print(f"Error controlling plug {ip}: {e}")
        return False


async def get_plug_power_details(ip):
    """Read power uptime for backends that must wait before transmitting."""
    plug = None
    try:
        plug = await Discover.discover_single(
            ip, username=TAPO_EMAIL, password=TAPO_PASSWORD
        )
        await plug.update()
        on_seconds = None
        on_since = plug.on_since if plug.is_on else None
        if on_since is not None:
            on_seconds = max(0, int((plug.time - on_since).total_seconds()))
        return {"plug_status": plug.is_on, "on_seconds": on_seconds}
    finally:
        if plug is not None and getattr(plug, "protocol", None):
            await plug.protocol.close()

def cancel_print_job(printer, job_id):
    """Cancel a specific CUPS print job."""
    try:
        result = subprocess.run(
            ["cancel", f"{printer}-{job_id}"], capture_output=True, text=True
        )
        if result.returncode == 0:
            return True, None

        error_message = result.stderr.strip() or result.stdout.strip() or "Failed to cancel print job"
        return False, error_message
    except Exception as e:
        print(f"Error cancelling print job {printer}-{job_id}: {e}")
        return False, str(e)

@app.route('/')
def index():
    return render_template('dashboard.html')

@app.route('/api/status')
def get_status():
    """Get current status of all printers"""
    now = time.time()
    pending_jobs = get_pending_jobs()
    recent_jobs = get_recent_completed_jobs(limit=10)
    triggered_job = maybe_disable_auto_off_for_allowed_users(
        pending_jobs=pending_jobs,
        recent_jobs=recent_jobs,
    )
    runtime_config = load_runtime_config()
    current_turn_off_delay = runtime_config['turn_off_delay']
    auto_off_disabled_until = runtime_config['auto_off_disabled_until']
    auto_off_disabled = auto_off_disabled_until > now
    auto_off_disabled_remaining = max(0, int(auto_off_disabled_until - now))
    auto_off_disable_duration = runtime_config['auto_off_disable_duration']
    auto_off_disable_users = runtime_config.get('auto_off_disable_users', [])

    # Get countdowns directly from journalctl logs
    journal_countdowns = get_printer_countdowns()

    printers_data = {}

    for printer, ip in PRINTERS.items():
        has_jobs = cups_queue_has_jobs(printer)
        plug_status = asyncio.run(get_plug_status(ip))

        # Use countdown from journalctl if available, otherwise calculate
        countdown_remaining = 0
        if plug_status:
            if has_jobs:
                # If printer has jobs, countdown starts after jobs are done
                countdown_remaining = -1  # Special value to indicate active with jobs
            elif printer in journal_countdowns:
                # Use countdown directly from journalctl
                countdown_remaining = journal_countdowns[printer]
            else:
                # Fallback: calculate using same logic as main service
                last_job = global_state['last_job_time'].get(printer, 0)
                if last_job > 0:
                    remaining = current_turn_off_delay - (now - last_job)
                    countdown_remaining = max(0, int(remaining))
                else:
                    # Just turned on, start countdown now
                    global_state['last_job_time'][printer] = now
                    countdown_remaining = current_turn_off_delay

        printers_data[printer] = {
            'has_jobs': has_jobs,
            'plug_status': plug_status,
            'countdown_remaining': countdown_remaining,
            'ip': ip
        }

    return jsonify({
        'printers': printers_data,
        'config': {
            'turn_off_delay': current_turn_off_delay,
            'actual_turn_off_delay': current_turn_off_delay,
            'auto_off_disabled': auto_off_disabled,
            'auto_off_disabled_remaining': auto_off_disabled_remaining,
            'auto_off_disabled_until': auto_off_disabled_until,
            'auto_off_disable_duration': auto_off_disable_duration,
            'auto_off_disable_duration_label': format_duration_label(auto_off_disable_duration),
            'auto_off_disable_users': auto_off_disable_users,
            'auto_off_triggered_by_user_job': triggered_job,
            'auto_off_last_trigger': runtime_config.get('auto_off_last_trigger'),
        },
        'timestamp': now
    })

@app.route('/api/plug/<printer>/status', methods=['GET'])
def get_printer_power_details(printer):
    if printer not in PRINTERS:
        return jsonify({'error': 'Printer not found'}), 404
    try:
        details = asyncio.run(get_plug_power_details(PRINTERS[printer]))
    except Exception as exc:
        app.logger.warning("Power status failed for %s: %s", printer, type(exc).__name__)
        return jsonify({'error': 'Unable to read printer power status'}), 503
    details['warmup_seconds'] = PRINTER_WARMUP_SECONDS.get(printer, 60)
    return jsonify(details)


@app.route('/api/plug/<printer>/<action>', methods=['POST'])
def control_printer_plug(printer, action):
    """Control a specific printer's plug"""
    if printer not in PRINTERS:
        return jsonify({'error': 'Printer not found'}), 404

    if action not in ['on', 'off']:
        return jsonify({'error': 'Invalid action'}), 400

    if action == 'off' and printer in duplex.DRIVERS and duplex.exchange(printer):
        return jsonify({'error': 'Finish or cancel the manual duplex job first.'}), 409

    ip = PRINTERS[printer]
    success = asyncio.run(control_plug(ip, action))

    if success:
        # Update global state
        global_state['plug_status'][printer] = (action == 'on')
        if action == 'on':
            global_state['last_job_time'][printer] = time.time()
        elif action == 'off':
            global_state['last_job_time'][printer] = 0

        return jsonify({'success': True})
    else:
        return jsonify({'error': 'Failed to control plug'}), 500

@app.route('/api/config', methods=['GET', 'POST'])
def handle_config():
    """Get or update configuration"""
    if request.method == 'GET':
        current_delay = get_turn_off_delay()
        return jsonify({
            'turn_off_delay': current_delay,
            'auto_off_disabled': is_auto_off_disabled(),
            'auto_off_disable_duration': get_auto_off_disable_duration(),
            'auto_off_disable_users': get_auto_off_disable_users(),
        })
    elif request.method == 'POST':
        data = request.get_json() or {}

        try:
            if 'turn_off_delay' in data:
                delay = int(data['turn_off_delay'])
                if 60 <= delay <= 3600:  # Between 1 minute and 1 hour
                    set_turn_off_delay(delay)
                else:
                    return jsonify({'error': 'Invalid delay value'}), 400

            if 'auto_off_disable_users' in data:
                users = data['auto_off_disable_users']
                if isinstance(users, str):
                    users = [user.strip() for user in users.split(',')]
                elif not isinstance(users, list):
                    return jsonify({'error': 'auto_off_disable_users must be a list or comma-separated string'}), 400
                set_auto_off_disable_users(users)

            if 'turn_off_delay' not in data and 'auto_off_disable_users' not in data:
                return jsonify({'error': 'Missing supported config fields'}), 400

            return jsonify({'success': True})
        except Exception as e:
            print(f"Error updating runtime config: {e}")
            return jsonify({'error': 'Failed to update config'}), 500

@app.route('/api/disable_auto_off', methods=['POST'])
def disable_auto_off():
    """Temporarily disable auto-off for 2 hours."""
    try:
        disable_auto_off_config()
        return jsonify({'success': True})
    except Exception as e:
        print(f"Error disabling auto-off: {e}")
        return jsonify({'error': 'Failed to disable auto-off'}), 500

@app.route('/api/enable_auto_off', methods=['POST'])
def enable_auto_off():
    """Re-enable auto-off immediately."""
    try:
        enable_auto_off_config()
        return jsonify({'success': True})
    except Exception as e:
        print(f"Error enabling auto-off: {e}")
        return jsonify({'error': 'Failed to enable auto-off'}), 500

@app.get('/api/duplex')
def waiting_for_reload():
    waiting = {}
    for queue in duplex.DRIVERS.keys() & PRINTERS.keys():
        state = duplex.exchange(queue)
        if state:
            waiting[queue] = state
    return jsonify(waiting), 200, {'Cache-Control': 'no-store'}


@app.post('/api/jobs/<printer>/<int:job_id>/continue')
def continue_duplex(printer, job_id):
    if printer not in PRINTERS or printer not in duplex.DRIVERS:
        return jsonify({'error': 'Unknown manual duplex printer'}), 404
    data = request.get_json(silent=True)
    token = data.get('token') if isinstance(data, dict) else None
    if not isinstance(token, str) or len(token) != 32:
        return jsonify({'error': 'Missing reload confirmation'}), 400
    if duplex.exchange(printer, f'continue {job_id} {token}') is not True:
        return jsonify({'error': 'This reload request is no longer active. Refresh the dashboard.'}), 409
    return jsonify({'success': True})


@app.route('/api/jobs')
def get_jobs():
    """Get pending print jobs"""
    jobs = get_pending_jobs()
    maybe_disable_auto_off_for_allowed_users(pending_jobs=jobs)
    return jsonify({'jobs': jobs})

@app.route('/api/jobs/<printer>/<job_id>/cancel', methods=['POST'])
def cancel_job(printer, job_id):
    """Cancel a specific pending print job."""
    if printer not in PRINTERS:
        return jsonify({'error': 'Printer not found'}), 404

    success, error_message = cancel_print_job(printer, job_id)
    if success:
        return jsonify({'success': True})
    return jsonify({'error': error_message}), 500

@app.route('/api/recent-jobs')
def get_recent_jobs():
    """Get the most recent completed print jobs"""
    jobs = get_recent_completed_jobs(3)
    maybe_disable_auto_off_for_allowed_users(recent_jobs=jobs)
    return jsonify({'jobs': jobs})

if __name__ == '__main__':
    # Initialize global state
    for printer in PRINTERS:
        global_state['plug_status'][printer] = False
        global_state['last_job_time'][printer] = 0

    app.run(host='0.0.0.0', port=5000, debug=True)
