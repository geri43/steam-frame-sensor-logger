#!/usr/bin/env python3
"""
Command-line:
    python3 frame_sensor_logger.py --fsync-seconds 1
"""

import argparse
import csv
import glob
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

POWER_SUPPLY_ATTRS = (
    "type", "status", "online", "health", "present", "capacity",
    "voltage_now", "voltage_avg", "voltage_ocv", "voltage_min",
    "voltage_min_design", "current_now", "current_avg", "power_now",
    "temp", "temp_alert_min", "temp_alert_max", "cycle_count",
    "charge_now", "charge_full", "charge_full_design",
    "energy_now", "energy_full", "energy_full_design",
    "time_to_empty_now", "time_to_full_now", "scope",
)

EXTRA_PATTERNS = (
    "/sys/class/hwmon/hwmon*/temp*_input",
    "/sys/class/hwmon/hwmon*/in*_input",
    "/sys/class/hwmon/hwmon*/curr*_input",
    "/sys/class/hwmon/hwmon*/power*_input",
    "/sys/class/hwmon/hwmon*/fan*_input",
    "/sys/class/hwmon/hwmon*/freq*_input",
    "/sys/class/regulator/regulator.*/microvolts",
    "/sys/class/regulator/regulator.*/state",
    "/sys/devices/system/cpu/cpufreq/policy*/scaling_cur_freq",
    "/sys/devices/system/cpu/cpufreq/policy*/scaling_max_freq",
    "/sys/devices/system/cpu/cpufreq/policy*/scaling_min_freq",
    "/sys/class/kgsl/kgsl-3d0/gpuclk",
    "/sys/class/kgsl/kgsl-3d0/gpubusy",
    "/sys/class/devfreq/*gpu*/cur_freq",
    "/sys/class/devfreq/*gpu*/available_frequencies",
    "/sys/class/thermal/thermal_zone*/temp",
    "/sys/class/thermal/cooling_device*/cur_state",
    "/sys/class/thermal/cooling_device*/max_state",
)

SYSTEM_FILES = {
    "uptime_s": "/proc/uptime",
    "loadavg": "/proc/loadavg",
    "meminfo": "/proc/meminfo",
    "pressure_cpu": "/proc/pressure/cpu",
    "pressure_memory": "/proc/pressure/memory",
    "pressure_io": "/proc/pressure/io",
}


def safe_read(path):
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read().strip().replace("\n", " | ")
    except (OSError, PermissionError):
        return ""


def clean_name(value):
    value = re.sub(r"[^A-Za-z0-9_.-]+", "_", value.strip())
    return value.strip("_")[:100] or "unknown"


def discover_sensors():
    found = {}
    for base in sorted(glob.glob("/sys/class/power_supply/*")):
        if not os.path.isdir(base):
            continue
        supply = os.path.basename(base)
        for attr in POWER_SUPPLY_ATTRS:
            path = os.path.join(base, attr)
            if os.path.isfile(path) and os.access(path, os.R_OK):
                if safe_read(path):
                    found[f"battery_{clean_name(supply)}_{attr}"] = path
    for pattern in EXTRA_PATTERNS:
        for path in sorted(glob.glob(pattern)):
            if not os.path.isfile(path) or not os.access(path, os.R_OK):
                continue
            parent = os.path.dirname(path)
            base = os.path.basename(path)
            label = safe_read(os.path.join(parent, "name"))
            if not label:
                label = safe_read(os.path.join(parent, "type"))
            if not label:
                label = os.path.basename(parent)
            key = clean_name(f"{label}_{base}")
            if key in found:
                key = clean_name(f"{os.path.basename(parent)}_{key}")
            found[key] = path
    return dict(sorted(found.items()))


def read_cpu_counters():
    try:
        with open("/proc/stat", "r") as f:
            line = f.readline()
        values = [int(x) for x in line.split()[1:]]
        idle = values[3] + (values[4] if len(values) > 4 else 0)
        return sum(values), idle
    except (OSError, ValueError, IndexError):
        return None


def cpu_usage(previous, current):
    if not previous or not current:
        return ""
    total = current[0] - previous[0]
    idle = current[1] - previous[1]
    if total <= 0:
        return ""
    return round(100.0 * (total - idle) / total, 1)


def kernel_reader(log_path, status_path, stop_evt):
    """Try journalctl, then dmesg follow mode. Failure is recorded, not fatal."""
    commands = []
    if shutil.which("journalctl"):
        commands.append(["journalctl", "-k", "-f", "-n", "0", "--no-pager", "-o", "short-monotonic"])
    if shutil.which("dmesg"):
        commands.append(["dmesg", "--follow", "--human"])
    if not commands:
        status_path.write_text("No journalctl or dmesg command found.\n", encoding="utf-8")
        return
    for command in commands:
        try:
            proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                    text=True, bufsize=1)
            with status_path.open("a", encoding="utf-8") as status:
                status.write("Started kernel capture: " + " ".join(command) + "\n")
            with log_path.open("a", encoding="utf-8", buffering=1) as out:
                while not stop_evt.is_set():
                    line = proc.stdout.readline()
                    if line:
                        stamp = datetime.now().astimezone().isoformat(timespec="milliseconds")
                        out.write(f"{stamp} {line}")
                        continue
                    if proc.poll() is not None:
                        break
                    time.sleep(0.1)
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    proc.kill()
            if stop_evt.is_set() or proc.returncode == 0:
                return
        except Exception as exc:
            with status_path.open("a", encoding="utf-8") as status:
                status.write(f"Kernel capture attempt failed: {exc}\n")
    with status_path.open("a", encoding="utf-8") as status:
        status.write("Kernel capture unavailable or permission denied. Try running with sudo.\n")


def write_system_snapshot(path):
    with path.open("w", encoding="utf-8") as out:
        out.write(f"captured_at={datetime.now().astimezone().isoformat()}\n")
        out.write(f"python={sys.version}\nplatform={sys.platform}\n")
        out.write(f"uid={os.getuid() if hasattr(os, 'getuid') else 'unknown'}\n")
        for key, source in SYSTEM_FILES.items():
            out.write(f"\n[{key}]\n{safe_read(source) or 'unavailable'}\n")
        for source in ("/etc/os-release", "/proc/cmdline"):
            out.write(f"\n[{source}]\n{safe_read(source) or 'unavailable'}\n")
        out.write("\n[power_supply_inventory]\n")
        for base in sorted(glob.glob("/sys/class/power_supply/*")):
            if os.path.isdir(base):
                out.write(f"{base}: {safe_read(os.path.join(base, 'type'))}\n")


class Session:
    """One logging session = one new frame_diag_* folder."""

    def __init__(self, root, fsync_seconds=5.0, interval=0.5, kernel_log=True):
        self.root = Path(root).expanduser()
        self.fsync_seconds = float(fsync_seconds)
        self.interval = interval
        self.kernel_log = kernel_log
        self.stop_evt = threading.Event()
        self.run_evt = threading.Event()      # set = sampling, cleared = paused
        self.run_evt.set()
        self.paused_ack = threading.Event()   # sampler confirms it has paused
        self.samples = 0
        self.error = None
        self.last_mono = 0.0
        self.last_cpu = ""
        self.last_batt = ""
        self.run_dir = None
        self.sampler = None
        self.kernel_thread = None

    # -- lifecycle ---------------------------------------------------------
    def start(self):
        self.root.mkdir(parents=True, exist_ok=True)
        base = "frame_diag_" + datetime.now().strftime("%Y%m%d_%H%M%S")
        run_dir, n = self.root / base, 1
        while run_dir.exists():
            n += 1
            run_dir = self.root / f"{base}_{n}"
        run_dir.mkdir()
        self.run_dir = run_dir
        self.sensors = discover_sensors()
        self.batt_key = next((k for k in self.sensors
                              if k.startswith("battery_") and k.endswith("_capacity")), None)
        write_system_snapshot(run_dir / "system_info.txt")
        with (run_dir / "sensor_inventory.txt").open("w", encoding="utf-8") as inv:
            for name, path in self.sensors.items():
                inv.write(f"{name}\t{path}\tinitial_value={safe_read(path)}\n")
        self.kernel_path = run_dir / "kernel.log"
        self.kernel_status = run_dir / "kernel_capture_status.txt"
        self.event(f"START (save to disk every {self.fsync_seconds:g}s)")
        if self.kernel_log:
            self.kernel_thread = threading.Thread(
                target=kernel_reader, args=(self.kernel_path, self.kernel_status, self.stop_evt), daemon=True)
            self.kernel_thread.start()
        self.sampler = threading.Thread(target=self._loop, daemon=True)
        self.sampler.start()

    def pause(self):
        self.run_evt.clear()
        self.paused_ack.wait(3)
        self.event("PAUSE")

    def resume(self):
        self.event("RESUME")
        self.paused_ack.clear()
        self.run_evt.set()

    def stop(self):
        self.stop_evt.set()
        self.run_evt.set()
        if self.sampler:
            self.sampler.join(timeout=15)
        if self.kernel_thread:
            self.kernel_thread.join(timeout=3)
        self.event(f"STOP ({self.samples} samples)")
        return self.run_dir

    def event(self, text):
        try:
            with (self.run_dir / "session_events.txt").open("a", encoding="utf-8") as f:
                f.write(f"{datetime.now().astimezone().isoformat(timespec='milliseconds')}  {text}\n")
        except OSError:
            pass

    def kernel_summary(self):
        if not self.kernel_log:
            return "Kernel log: disabled"
        status = safe_read(self.kernel_status) if self.kernel_status.exists() else ""
        try:
            size = self.kernel_path.stat().st_size
            head = self.kernel_path.read_text(errors="replace")[:2000]
        except OSError:
            size, head = 0, ""
        if "Started" not in status:
            return "Kernel log: NOT captured (try running with sudo)"
        if re.search(r"insufficient permissions|permission denied|not permitted", head, re.I):
            return "Kernel log: permission denied (needs sudo)"
        return f"Kernel log: captured ({size // 1024} KB)" if size else "Kernel log: started, nothing logged yet"

    # -- sampling thread -------------------------------------------------
    def _loop(self):
        columns = list(self.sensors.keys())
        fields = ["local_time", "epoch_s", "monotonic_s", "cpu_busy_pct"] + columns + \
                 ["loadavg", "mem_available_kB", "psi_cpu", "psi_memory", "psi_io"]
        try:
            with (self.run_dir / "sensors.csv").open("w", newline="", encoding="utf-8") as fh:
                w = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
                w.writeheader()
                fh.flush()
                os.fsync(fh.fileno())
                prev = read_cpu_counters()
                t0 = time.monotonic()
                last_sync = t0
                while not self.stop_evt.is_set():
                    if not self.run_evt.is_set():
                        fh.flush()
                        os.fsync(fh.fileno())
                        self.paused_ack.set()
                        self.run_evt.wait()           # blocks until resume or stop
                        prev = read_cpu_counters()    # don't average CPU load across the pause
                        last_sync = time.monotonic()
                        continue
                    cycle = time.monotonic()
                    cur = read_cpu_counters()
                    busy = cpu_usage(prev, cur)
                    prev = cur
                    row = {
                        "local_time": datetime.now().astimezone().isoformat(timespec="milliseconds"),
                        "epoch_s": f"{time.time():.3f}",
                        "monotonic_s": f"{time.monotonic() - t0:.3f}",
                        "cpu_busy_pct": busy,
                    }
                    for name, path in self.sensors.items():
                        row[name] = safe_read(path)
                    row["loadavg"] = safe_read("/proc/loadavg")
                    m = re.search(r"MemAvailable:\s+(\d+)", safe_read("/proc/meminfo"))
                    row["mem_available_kB"] = m.group(1) if m else ""
                    row["psi_cpu"] = safe_read("/proc/pressure/cpu")
                    row["psi_memory"] = safe_read("/proc/pressure/memory")
                    row["psi_io"] = safe_read("/proc/pressure/io")
                    w.writerow(row)
                    self.samples += 1
                    self.last_mono = time.monotonic() - t0
                    self.last_cpu = busy
                    self.last_batt = row.get(self.batt_key, "") if self.batt_key else ""
                    now = time.monotonic()
                    if now - last_sync >= self.fsync_seconds:
                        fh.flush()
                        os.fsync(fh.fileno())
                        last_sync = now
                    remaining = self.interval - (time.monotonic() - cycle)
                    if remaining > 0:
                        self.stop_evt.wait(remaining)
                fh.flush()
                os.fsync(fh.fileno())
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {exc}"
            try:
                with (self.run_dir / "logger_error.txt").open("a", encoding="utf-8") as e:
                    e.write(f"{datetime.now().isoformat()}: {self.error}\n")
            except OSError:
                pass
            self.stop_evt.set()


# ---------------------------------------------------------------------------
# Command-line mode (unchanged behaviour)
# ---------------------------------------------------------------------------
def run_cli():
    p = argparse.ArgumentParser(description="Log Linux handheld power/thermal data before a crash.")
    p.add_argument("--interval", type=float, default=0.5, help="sampling interval in seconds (default 0.5)")
    p.add_argument("--output", default=str(Path.home()), help="directory in which to create the diagnostic folder")
    p.add_argument("--fsync-seconds", type=float, default=None, help="force data to storage every N seconds")
    p.add_argument("--no-kernel-log", action="store_true", help="disable kernel-message capture")
    a = p.parse_args()
    
    # Ask for fsync interval only when not explicitly provided.
    if a.fsync_seconds is None:
        while True:
            try:
                answer = input(
                    "How often should data be written to disk (enter a number between 1 - 5)? "
                    "[press enter for default 5 seconds]: "
                ).strip()

                if not answer:
                    a.fsync_seconds = 5.0
                    break

                value = float(answer)

                if value < 1:
                    print("Please enter a number greater than 1.")
                    continue

                a.fsync_seconds = value
                break

            except ValueError:
                print("Please enter a valid number, or press Enter for 5 seconds.")
            except (EOFError, KeyboardInterrupt):
                print("\nUsing default: 5 seconds.")
                a.fsync_seconds = 5.0
                break

    print(f"\nDisk flush interval: {a.fsync_seconds:g} seconds")
    
    if a.interval < 0.2:
        p.error("--interval below 0.2s is discouraged; use 0.5s or slower")
    if a.fsync_seconds < 1:
        p.error("--fsync-seconds must be at least 1")
    stop = threading.Event()
    signal.signal(signal.SIGINT, lambda *_: stop.set())
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    s = Session(a.output, a.fsync_seconds, a.interval, not a.no_kernel_log)
    s.start()
    print(f"Diagnostic folder: {s.run_dir}\nSensors: {len(s.sensors)} · every {a.interval:g}s · Ctrl+C to stop.")
    while not stop.is_set() and not s.error:
        stop.wait(0.5)
    s.stop()
    print(f"\nStopped. Samples written: {s.samples}\nLogs saved in: {s.run_dir}\n{s.kernel_summary()}")
    return 1 if s.error else 0


if __name__ == "__main__":
    sys.exit(run_cli())
