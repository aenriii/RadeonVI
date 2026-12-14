#!/usr/bin/env python3
"""
Automated hands-free world-entry, static baseline, 360-degree camera-spin and
optional walk-around profiler/benchmark for VODKA Linux + AMD.

Features:
- Creates virtual /dev/uinput Xbox 360 gamepad + keyboard BEFORE Wine launches.
- Shows live on-screen FPS / 1% low / 0.1% low / VRAM overlay (LARP_PERF_OVERLAY=1)
  by default (opt out with --no-overlay).
- Supports PortWatch Lab presets (--preset portwatch-rt, etc.) and FG (--fg 2x).
- --frames logs every frame with MangoHud (HUD hidden): true 1%/0.1% lows,
  frame-to-frame deltas and spike counts per phase. On for evidence runs.
- Samples VRAM/GTT (sysfs), GPU temperature/clock and the game process's RAM
  at 1 Hz; records commit, Proton, vkd3d-proton, Mesa, kernel and a scrubbed
  env allowlist with every report.
- --portwatch-evidence checks the run against PortWatch's settings rule
  (4K output from 1440p FSR Quality, RT on, no frame generation, 0 critical
  errors) and only then exports a PresentMon-style frame log
  (portwatch-frames.csv) that the Lab's log check accepts.
  --evidence-minutes 5 makes it a full-weight (>= 5 min in-world) session.
- Appends results to $LARP_DATA_LINUX/lab_runs.json (skipped with
  VODKA_LAB_RECORD=0, as A/B harnesses do).
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import platform
import re
import shutil
import signal
import statistics
import struct
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import portwatch_log as pw  # noqa: E402

FORK_REPO_URL = "https://github.com/Andbal23/RadeonVI"
ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
# Startup pipeline compilation is over: v0.6.3 logs the first line when the
# startup hold ends; the second is the pre-v0.6.3 wording.
PIPELINES_DRAINED = (
    "pipelines: startup queue drained",
    "pipelines: every queued one is made",
)
# The title's render phases are built (not the end of startup compilation:
# since v0.6.3 menu input is no longer held while bursts compile).
PIPELINES_PHASES = "pipelines: the title's render phases are built"
# How long after the render phases (to start tapping) or after world entry
# (to start the measured window) to wait for the drained line before going on.
DRAIN_WAIT_SECS = 60.0

EV_SYN = 0x00
EV_KEY = 0x01
EV_ABS = 0x03
SYN_REPORT = 0x00

UI_DEV_CREATE = 0x5501
UI_DEV_DESTROY = 0x5502
UI_SET_EVBIT = 0x40045564
UI_SET_KEYBIT = 0x40045565
UI_SET_ABSBIT = 0x40045567
UI_DEV_SETUP = 0x405C5503
UI_ABS_SETUP = 0x401C5504

BUS_USB = 0x03

KEY_ESC = 1
KEY_ENTER = 28
KEY_F9 = 67
KEY_F10 = 68

BTN_SOUTH = 0x130
BTN_EAST = 0x131
BTN_START = 0x13B

ABS_X = 0x00
ABS_Y = 0x01
ABS_RX = 0x03
ABS_RY = 0x04

FPS_RE = re.compile(
    r"(?P<fps>\d+\.\d+)\s+fps,\s+(?P<ms>\d+\.\d+)\s+ms/frame\s+\((?P<prep>\d+\.\d+)\s+ms preparing:.*?\),\s+(?P<draws>\d+)\s+draws/frame;\s+dropped per frame:\s+(?P<dropped>\d+)\s+without a host pipeline\s+\((?P<making>\d+)\s+being made\)"
)
PRESENT_RE = re.compile(
    r"times between presents over \d+ frames:\s+shortest (?P<min>\d+\.\d+) ms, median (?P<med>\d+\.\d+), 95th percentile (?P<p95>\d+\.\d+), 99th (?P<p99>\d+\.\d+), longest (?P<max>\d+\.\d+)"
    r"(?:; change from one to the next: median (?P<dmed>\d+\.\d+) ms, 95th percentile (?P<dp95>\d+\.\d+), largest (?P<dmax>\d+\.\d+))?"
)
# Shared with verify-log.sh and the launcher (scripts/portwatch_log.py).
CRITICAL_RE = pw.CRITICAL_RE
# The layer runs without a host GPU: stop waiting for the world at once.
NO_HOST_DEVICE = "host device: no D3D12 device"
# Variables recorded with each run (values that look like paths are scrubbed).
ENV_ALLOW_RE = re.compile(r"^(LARP_|VKD3D_|RADV_|MESA_|ACO_|AMD_|DXVK_|WINE|PROTON_|VODKA_|GLIBC_TUNABLES$|MANGOHUD$)")
ENV_DENY_RE = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|_KEY$|URL$")


class UInputDevice:
    def __init__(self, name: str, vendor: int, product: int, keys: list[int], abs_axes: list[int]):
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        if keys:
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_KEY)
            for k in keys:
                fcntl.ioctl(self.fd, UI_SET_KEYBIT, k)
        if abs_axes:
            fcntl.ioctl(self.fd, UI_SET_EVBIT, EV_ABS)
            for ax in abs_axes:
                fcntl.ioctl(self.fd, UI_SET_ABSBIT, ax)
                abs_setup = struct.pack("H2x6i", ax, 0, -32768, 32767, 16, 128, 0)
                fcntl.ioctl(self.fd, UI_ABS_SETUP, abs_setup)
        setup = struct.pack("HHHH80sI", BUS_USB, vendor, product, 0x0110, name.encode("utf-8")[:79], 0)
        fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(self.fd, UI_DEV_CREATE)

    def emit(self, ev_type: int, code: int, value: int) -> None:
        t = time.time()
        sec = int(t)
        usec = int((t - sec) * 1_000_000)
        os.write(self.fd, struct.pack("llHHi", sec, usec, ev_type, code, value))

    def syn(self) -> None:
        self.emit(EV_SYN, SYN_REPORT, 0)

    def tap_key(self, code: int, hold: float = 0.08) -> None:
        self.emit(EV_KEY, code, 1)
        self.syn()
        time.sleep(hold)
        self.emit(EV_KEY, code, 0)
        self.syn()

    def set_abs(self, code: int, value: int) -> None:
        self.emit(EV_ABS, code, value)
        self.syn()

    def close(self) -> None:
        if self.fd >= 0:
            try:
                fcntl.ioctl(self.fd, UI_DEV_DESTROY)
            except OSError:
                pass
            os.close(self.fd)
            self.fd = -1


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="VODKA Linux+AMD automated world-entry, 1%/0.1% low & PortWatch Lab benchmark")
    p.add_argument(
        "--preset",
        default="custom",
        choices=["custom", "portwatch-rt", "4k-hdr-balanced", "4k-hdr-fg", "1440p-hdr-quality"],
        help="Apply a standard benchmark preset",
    )
    res = p.add_mutually_exclusive_group()
    res.add_argument("--4k", dest="res", action="store_const", const="--4k")
    res.add_argument("--1440p", dest="res", action="store_const", const="--1440p")
    sizes = Path(__file__).with_name("lib").joinpath("resolutions.txt").read_text().split()
    res.add_argument("--resolution", dest="res", type=str.lower, choices=sizes, metavar="WxH")
    hdr = p.add_mutually_exclusive_group()
    hdr.add_argument("--hdr", dest="hdr", action="store_const", const="--hdr")
    hdr.add_argument("--sdr", dest="hdr", action="store_const", const="--sdr")
    p.add_argument(
        "--gamescope",
        action="store_true",
        default=os.environ.get("LARP_GAMESCOPE", "0").lower() in ("1", "on", "yes", "true"),
        help="Run inside a nested gamescope at the run's resolution, scaled to the display "
        "(4K on a smaller monitor); SDR only. On by default when LARP_GAMESCOPE=1",
    )
    p.add_argument("--profile", action="store_true", help="Enable LARP_CARD_TIMES=1 GPU breakdown")
    p.add_argument("--no-overlay", action="store_true", help="Hide the live on-screen FPS/1%%/0.1%% overlay")
    p.add_argument("--capture-screenshots", action="store_true", help="Capture full-resolution screenshots via LARP_CAPTURE during static & spin")
    p.add_argument(
        "--portwatch-evidence",
        action="store_true",
        help="PortWatch evidence run: per-frame MangoHud log, 4K screenshots, conformance check, PresentMon-style portwatch-frames.csv",
    )
    p.add_argument(
        "--evidence-minutes",
        type=float,
        default=0.0,
        help="In-world session length in minutes (static + spin + walk-around); 5 or more gives a full-weight PortWatch report",
    )
    p.add_argument(
        "--roam",
        default="walk",
        choices=["walk", "spin", "still"],
        help="What the session does after the spin phase when --evidence-minutes asks for more time (default: walk with camera turns)",
    )
    p.add_argument(
        "--frames",
        action="store_true",
        help="Log every frame with MangoHud (HUD hidden) for true 1%%/0.1%% lows and stability metrics (on with --portwatch-evidence)",
    )
    p.add_argument(
        "--min-frame-secs",
        type=float,
        default=None,
        help="Least in-world seconds of MangoHud frames for per-frame statistics (default: 60 for evidence, 10 otherwise)",
    )
    p.add_argument(
        "--warmup-secs",
        type=float,
        default=0.0,
        help="Extra seconds in the world before measuring (A/B only; evidence runs keep the PortWatch protocol)",
    )
    p.add_argument(
        "--exe-name",
        default=os.environ.get("PORTWATCH_EXE_NAME") or pw.DEFAULT_EXE_NAME,
        help="Game process name for the PortWatch frame log and the RAM sampler (the build's exe_name; default vodka.exe)",
    )
    p.add_argument("--aniso", choices=["off", "2", "4", "8", "16"], help="Override the minimum texture anisotropy for this run")
    p.add_argument("--fps-cap", type=int, default=60, help="Frame-rate cap (default: 60)")
    p.add_argument("--upscaler", default=None, choices=["off", "fsr", "xess", "dlss"])
    p.add_argument("--mode", default=None, choices=["native", "ultra quality", "quality", "balanced", "performance", "ultra performance"])
    p.add_argument("--fg-backend", choices=["fsr", "xess"], default="fsr")
    p.add_argument("--fg", default=None, choices=["off", "2x"], help="Frame generation override")
    p.add_argument("--spin-secs", type=int, default=20, help="Duration of 360° camera-spin phase")
    p.add_argument("--settle-secs", type=int, default=12, help="Duration of static baseline phase")
    p.add_argument("--timeout", type=int, default=900, help="Max wait for pipelines + world entry (s)")
    p.add_argument("--log", default="/tmp/vodka_autobench.log", help="Log output path")
    p.add_argument("--report", default="/tmp/vodka_autobench_report.json", help="JSON report output path")
    p.set_defaults(res=None, hdr=None)
    args = p.parse_args()

    preset_defaults = {
        "custom": ("--4k", "--hdr", "fsr", "balanced", "off"),
        "portwatch-rt": ("--4k", "--hdr", "fsr", "quality", "off"),
        "4k-hdr-balanced": ("--4k", "--hdr", "fsr", "balanced", "off"),
        "4k-hdr-fg": ("--4k", "--hdr", "fsr", "balanced", "2x"),
        "1440p-hdr-quality": ("--1440p", "--hdr", "fsr", "quality", "off"),
    }[args.preset]
    if args.res is None:
        args.res = preset_defaults[0]
    if args.gamescope:
        # run-linux.sh does not use Wayland HDR10 inside gamescope.
        if args.hdr == "--hdr":
            p.error("--gamescope runs in SDR: use --sdr")
        args.hdr = "--sdr"
    if args.hdr is None:
        args.hdr = preset_defaults[1]
    if args.upscaler is None:
        args.upscaler = preset_defaults[2]
    if args.mode is None:
        args.mode = preset_defaults[3]
    if args.fg is None:
        args.fg = preset_defaults[4]
    if args.preset == "portwatch-rt":
        args.capture_screenshots = True
    if args.evidence_minutes < 0:
        p.error("--evidence-minutes must not be negative")
    args.exe_name = pw.safe_app_name(args.exe_name)
    if args.portwatch_evidence:
        if (args.preset, args.res, args.upscaler, args.mode, args.fg) != (
            "portwatch-rt", "--4k", "fsr", "quality", "off"
        ) or args.no_overlay:
            p.error("--portwatch-evidence requires the 4K portwatch-rt defaults (FSR Quality, FG off) and an overlay")
        if not shutil.which("mangohud"):
            p.error("--portwatch-evidence requires MangoHud")
        if args.warmup_secs:
            p.error("--warmup-secs is for A/B runs; evidence runs follow the PortWatch protocol unchanged")
        if args.evidence_minutes and args.evidence_minutes * 60 < 70:
            p.error("--evidence-minutes must give at least 70 s in the world (PortWatch logs need 60 s)")
        args.frames = True
        args.settle_secs = max(args.settle_secs, 70 - args.spin_secs)
    if args.frames and not shutil.which("mangohud"):
        print("warning: --frames needs MangoHud; falling back to the layer's 5 s windows (proxy lows)", file=sys.stderr)
        args.frames = False
    if args.min_frame_secs is None:
        args.min_frame_secs = pw.LOG_MIN_SECONDS if args.portwatch_evidence else 10.0
    # Seconds after the spin phase to reach the asked session length.
    args.roam_secs = max(0, int(round(args.evidence_minutes * 60)) - args.settle_secs - args.spin_secs)
    return args


def scale_for_mode(mode: str) -> str:
    return {
        "native": "1.0",
        "ultra quality": "0.77",
        "quality": "0.6666667",
        "balanced": "0.58",
        "performance": "0.5",
        "ultra performance": "0.33333334",
    }[mode]


def ms_to_fps(ms: float | None) -> float | None:
    if ms is None or ms <= 0:
        return None
    return round(1000.0 / ms, 2)


def summarize_phase(lines: list[str]) -> dict:
    """Summary of the layer's 5-second report windows in `lines`.

    The lows here are proxies (no per-frame data): the 1% low is the median
    of the windows' 99th-percentile present intervals and the 0.1% low the
    95th percentile of the windows' longest intervals, so one hitch does not
    decide it. A present-interval window counts only if the frame-rate line
    after it shows the world (>= 500 draws/frame). merge_frames() replaces
    them with true lows when MangoHud frames exist."""
    fps_vals, ms_vals, prep_vals, draws_vals, dropped_vals, making_vals = [], [], [], [], [], []
    med_vals, p95_vals, p99_vals, max_vals = [], [], [], []
    dp95_vals, dmax_vals = [], []
    card_times = []
    pending = None
    for raw_line in lines:
        line = ANSI_RE.sub("", raw_line)
        if m := PRESENT_RE.search(line):
            pending = m
        if m := FPS_RE.search(line):
            draws = int(m.group("draws"))
            if draws >= 500:
                fps_vals.append(float(m.group("fps")))
                ms_vals.append(float(m.group("ms")))
                prep_vals.append(float(m.group("prep")))
                draws_vals.append(draws)
                dropped_vals.append(int(m.group("dropped")))
                making_vals.append(int(m.group("making")))
                if pending is not None:
                    med_vals.append(float(pending.group("med")))
                    p95_vals.append(float(pending.group("p95")))
                    p99_vals.append(float(pending.group("p99")))
                    max_vals.append(float(pending.group("max")))
                    if pending.group("dp95") is not None:
                        dp95_vals.append(float(pending.group("dp95")))
                        dmax_vals.append(float(pending.group("dmax")))
            pending = None
        if "LARP_CARD_TIMES" in line:
            card_times.append(line.strip())
    avg = lambda xs: round(sum(xs) / len(xs), 2) if xs else None
    med_ms = avg(med_vals)
    p95_ms = max(p95_vals) if p95_vals else None
    p99_ms = round(statistics.median(p99_vals), 2) if p99_vals else None
    p999_ms = round(pw.percentile(max_vals, 95.0), 2) if max_vals else None
    worst_ms = max(max_vals) if max_vals else None
    return {
        "samples": len(fps_vals),
        "avg_fps": avg(fps_vals),
        "min_fps": min(fps_vals) if fps_vals else None,
        "max_fps": max(fps_vals) if fps_vals else None,
        "median_fps": ms_to_fps(med_ms),
        "p95_fps": ms_to_fps(p95_ms),
        "p1_low_fps": ms_to_fps(p99_ms),
        "p01_low_fps": ms_to_fps(p999_ms),
        "proxy_p1_low_fps": ms_to_fps(p99_ms),
        "proxy_p01_low_fps": ms_to_fps(p999_ms),
        "lows_source": "proxy",
        "avg_ms": avg(ms_vals),
        "avg_prep_ms": avg(prep_vals),
        "avg_draws": round(sum(draws_vals) / len(draws_vals)) if draws_vals else None,
        "max_dropped_no_pipe": max(dropped_vals) if dropped_vals else None,
        "max_making": max(making_vals) if making_vals else None,
        "median_present_ms": med_ms,
        "p95_present_ms": p95_ms,
        "p99_present_ms": p99_ms,
        "worst_present_ms": worst_ms,
        "window_delta_p95_ms": max(dp95_vals) if dp95_vals else None,
        "window_delta_max_ms": max(dmax_vals) if dmax_vals else None,
        "card_times": card_times[-8:],
    }


# Per-frame keys copied over a phase summary's proxies.
FRAME_KEYS = (
    "avg_fps", "avg_ms", "p1_low_fps", "p01_low_fps", "p1_pct_fps", "p01_pct_fps", "median_ms", "p99_ms", "p999_ms",
    "worst_ms", "worst_at_secs", "delta_median_ms", "delta_p95_ms", "delta_max_ms", "spikes_50", "spikes_100", "cov",
    "lows_source",
)


def merge_frames(summary: dict, frames: dict | None) -> dict:
    """Overlay per-frame statistics on a phase summary. The window-based
    average stays as `log_avg_fps`."""
    if not frames:
        return summary
    summary["log_avg_fps"] = summary.get("avg_fps")
    summary["log_avg_ms"] = summary.get("avg_ms")
    for k in FRAME_KEYS:
        summary[k] = frames.get(k)
    summary["frames"] = frames.get("frames")
    summary["frame_secs"] = frames.get("duration_secs")
    return summary


def _read_env_key(root: Path, key: str) -> str:
    if key in os.environ and os.environ[key]:
        return os.environ[key]
    env_file = root / "linux.env"
    if env_file.exists():
        for raw in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
            s = raw.strip()
            if s.startswith("export "):
                s = s[7:].strip()
            if s.startswith(f"{key}="):
                return s.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def _detect_git_meta(root: Path) -> dict[str, str]:
    commit = ""
    branch = ""
    try:
        commit = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
        ).stdout.strip()
        branch = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"],
            capture_output=True,
            text=True,
            timeout=3,
        ).stdout.strip()
        dirty = bool(subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            timeout=5,
        ).stdout.strip())
    except Exception:
        dirty = None
    if not commit:
        # An install without a checkout (the Nix package): its wrappers set
        # RADEONVI_VERSION to <release>-<short commit>, or -dirty.
        version = os.environ.get("RADEONVI_VERSION", "")
        rev = version.rpartition("-")[2]
        if rev and rev != "dirty" and re.fullmatch(r"[0-9a-f]{7,40}", rev):
            commit, dirty = rev, False
        elif version:
            commit, dirty = version, True
    return {"repo_url": FORK_REPO_URL, "git_commit": commit, "git_branch": branch, "git_dirty": dirty}


def _proton_version(root: Path) -> str:
    """The `version` file of PROTON_DIR (or the newest GE-Proton found)."""
    pdir = _read_env_key(root, "PROTON_DIR")
    cands = [Path(os.path.expandvars(os.path.expanduser(pdir)))] if pdir else []
    if not cands:
        for base in (Path.home() / ".local/share/Steam/compatibilitytools.d", Path.home() / ".steam/root/compatibilitytools.d"):
            cands += sorted(base.glob("GE-Proton*"), reverse=True)
    for cand in cands:
        vf = cand / "version"
        if vf.is_file():
            try:
                return vf.read_text(encoding="utf-8", errors="replace").strip().split()[-1]
            except (OSError, IndexError):
                pass
    return ""


def scrub_env(env: dict[str, str]) -> dict[str, str]:
    """The allow-listed variables of the game's environment. Values that
    look like paths become [PATH]; secrets-like names are dropped."""
    out: dict[str, str] = {}
    for k in sorted(env):
        if not ENV_ALLOW_RE.match(k) or ENV_DENY_RE.search(k):
            continue
        v = env[k]
        if "/" in v or "\\" in v or re.match(r"^[A-Za-z]:", v):
            v = "[PATH]"
        out[k] = v[:200]
    return out


def collect_meta(root: Path, env: dict[str, str], health: dict, hw: dict, git_meta: dict) -> dict:
    """What a run ran on, for A/B reproducibility (no paths, no linux.env)."""
    mango = ""
    if shutil.which("mangohud"):
        try:
            mango = subprocess.run(["mangohud", "--version"], capture_output=True, text=True, timeout=3).stdout.strip()
        except Exception:
            pass
    return {
        "git_commit": git_meta.get("git_commit", ""),
        "git_branch": git_meta.get("git_branch", ""),
        "git_dirty": git_meta.get("git_dirty"),
        "build_id": health.get("build_id", ""),
        "proton": hw.get("proton", ""),
        "proton_version": _proton_version(root),
        "vkd3d_proton": health.get("vkd3d_version", ""),
        "mesa": health.get("radv_driver", "") or hw.get("driver", ""),
        "kernel": hw.get("kernel", ""),
        "mangohud": mango,
        "env": scrub_env(env),
        "fsr4": health.get("fsr4_requested") or env.get("LARP_FSR4", ""),
        "fsr4_provider": health.get("fsr4_provider") or env.get("LARP_FSR4_PROVIDER", ""),
        "fsr_runs": health.get("fsr_runs", ""),
    }


def detect_hardware(root: Path | None = None, log_health: dict | None = None) -> dict:
    cpu = "Unknown CPU"
    try:
        for line in Path("/proc/cpuinfo").read_text(errors="replace").splitlines():
            if line.startswith("model name"):
                cpu = line.split(":", 1)[1].strip()
                break
    except OSError:
        pass
    ram_gb = 0
    try:
        for line in Path("/proc/meminfo").read_text(errors="replace").splitlines():
            if line.startswith("MemTotal:"):
                kb = int(line.split()[1])
                ram_gb = round(kb / (1024 * 1024))
                break
    except OSError:
        pass
    vram_gb = 0
    for p in sorted(Path("/sys/class/drm").glob("card*/device/mem_info_vram_total")):
        try:
            b = int(p.read_text().strip())
            if b > 0:
                vram_gb = round(b / (1024**3))
                break
        except Exception:
            pass
    gpu = "AMD Radeon GPU"
    driver = ""
    try:
        vk_env = os.environ.copy()
        if root is not None:
            mesa_icd = _read_env_key(root, "MESA_ICD")
            if mesa_icd and Path(mesa_icd).is_file():
                vk_env["VK_DRIVER_FILES"] = mesa_icd
        vk_out = subprocess.run(["vulkaninfo", "--summary"], capture_output=True, text=True, timeout=4, env=vk_env).stdout
        cur_dev = ""
        cur_drv = ""
        cur_info = ""
        for line in vk_out.splitlines():
            s = line.strip()
            if s.startswith("deviceName"):
                cur_dev = s.split("=", 1)[1].strip()
                cur_drv = ""
                cur_info = ""
            elif s.startswith("driverName"):
                cur_drv = s.split("=", 1)[1].strip()
            elif s.startswith("driverInfo"):
                cur_info = s.split("=", 1)[1].strip()
                if cur_drv.lower() == "radv" or "radeon" in cur_dev.lower() or "amd" in cur_dev.lower():
                    if cur_dev:
                        gpu = cur_dev
                    driver = f"{cur_drv} ({cur_info})" if cur_drv and cur_info else (cur_info or cur_drv)
                    break
    except Exception:
        pass
    if gpu == "AMD Radeon GPU":
        try:
            out = subprocess.run(["lspci"], capture_output=True, text=True, timeout=3).stdout
            for line in out.splitlines():
                if "VGA compatible controller" in line or "Display controller" in line:
                    if "AMD" in line or "ATI" in line or "Radeon" in line:
                        gpu = line.split(":", 2)[-1].strip()
                        break
        except Exception:
            pass
    if log_health and log_health.get("radv_driver"):
        radv_ver = log_health["radv_driver"].split()[-1]
        if not driver:
            driver = log_health["radv_driver"]
        elif radv_ver not in driver:
            driver = f"{log_health['radv_driver']} (vulkaninfo: {driver})"

    os_name = "Linux"
    try:
        for line in Path("/etc/os-release").read_text(errors="replace").splitlines():
            if line.startswith("PRETTY_NAME="):
                os_name = line.split("=", 1)[1].strip().strip('"')
                break
    except OSError:
        pass

    kernel = platform.release() or "unknown"
    proton = "unknown"
    if root is not None:
        pdir = _read_env_key(root, "PROTON_DIR")
        if pdir:
            proton = Path(os.path.expandvars(os.path.expanduser(pdir))).name
        else:
            compat = Path.home() / ".local" / "share" / "Steam" / "compatibilitytools.d"
            for cand in sorted(compat.glob("GE-Proton*")):
                if (cand / "files" / "bin" / "wine").is_file():
                    proton = cand.name
                    break

    vkd3d = (log_health or {}).get("vkd3d_version") or (
        "custom-vkd3d" if (root is not None and _read_env_key(root, "VKD3D_DLL_DIR")) else "proton-builtin"
    )

    if os.environ.get("WAYLAND_DISPLAY"):
        session = "Wayland"
    elif os.environ.get("DISPLAY"):
        session = "X11"
    else:
        session = "Headless"
    desktop = os.environ.get("XDG_CURRENT_DESKTOP", "").strip()
    display_session = f"{session} ({desktop})" if desktop else session

    return {
        "gpu": gpu,
        "vram_gb": vram_gb,
        "driver": driver or "Mesa RADV",
        "cpu": cpu,
        "ram_gb": ram_gb,
        "os": os_name,
        "kernel": kernel,
        "proton": proton,
        "vkd3d": vkd3d,
        "display_session": display_session,
    }


def parse_log_health(log_path: Path) -> dict:
    raw_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    text = ANSI_RE.sub("", raw_text)
    lines = text.splitlines()
    critical_found = pw.critical_lines(lines)
    critical = len(critical_found)
    untrans = sum(1 for l in lines if "shader: does not translate" in l)
    quad_miss = sum(1 for l in lines if "quad mask variant: none" in l)
    # A title or an older engine can fall back to a different size.
    outputs = re.findall(r"swap chain: presenting to a window width=(\d+) height=(\d+)", text)
    renders = re.findall(r"max_render=(\d+x\d+) max_upscale=", text)
    hdr_active = any("swap chain: HDR10" in l for l in lines)
    fg_active = any(pw.FG_ACTIVE_RE.search(l) for l in lines)
    rt_on = any("host ray tracing: on" in l for l in lines)
    no_host_device = any(NO_HOST_DEVICE in l for l in lines)
    build_id = "vodka-linux-amd"
    for l in lines:
        if m := re.search(r'build="([^"]+)"', l):
            build_id = m.group(1).rstrip(";")
            break
        if m := re.search(r"(VODKA-BUILD-ID:[^;\"\s]+)", l):
            build_id = m.group(1).rstrip(";")
            break
    mip_bias = next((l.split("LARP_MIP_BIAS:", 1)[1].strip() for l in lines if "LARP_MIP_BIAS:" in l), "")
    fsr4_req = ""
    fsr4_provider = ""
    fsr_runs = ""
    for l in lines:
        if not fsr4_req and "run-linux: fsr4=" in l:
            if m := re.search(r"fsr4=([^\s]+)", l):
                fsr4_req = m.group(1)
            if m := re.search(r"provider=([^\s]+)", l):
                fsr4_provider = m.group(1)
        if not fsr_runs and "FSR: the title's upscaler context made" in l:
            if m := re.search(r'runs="([^"]+)"', l):
                fsr_runs = m.group(1)
            elif m := re.search(r"runs=([^\s]+)", l):
                fsr_runs = m.group(1)
    vkd3d_version = ""
    radv_driver = ""
    for l in lines:
        if not vkd3d_version:
            if m := re.search(r"vkd3d-proton\s*-\s*build:\s*([^\r\n]+?)\.?\s*$", l):
                vkd3d_version = m.group(1).strip()
        if not radv_driver:
            if m := re.search(r"Found device:.*?\((radv\s+[^)]+)\)", l, re.IGNORECASE):
                radv_driver = m.group(1).strip()
        if vkd3d_version and radv_driver:
            break
    return {
        "output_size": "x".join(outputs[-1]) if outputs else None,
        "max_render": renders[-1] if renders else None,
        "critical_errors": critical,
        "critical_first": [pw.short_line(l) for l in critical_found[:3]],
        "untranslated_shaders": untrans,
        "quad_mask_missing": quad_miss,
        "hdr_active": hdr_active,
        "fg_active": fg_active,
        "rt_on": rt_on,
        "no_host_device": no_host_device,
        "build_id": build_id,
        "mip_bias": mip_bias,
        "fsr4_requested": fsr4_req,
        "fsr4_provider": fsr4_provider,
        "fsr_runs": fsr_runs,
        "vkd3d_version": vkd3d_version,
        "radv_driver": radv_driver,
    }


def resolve_data_dir(root: Path) -> Path:
    data_dir = Path(os.environ.get("LARP_DATA_LINUX", Path.home() / ".local" / "share" / "vodka-linux-amd" / "data"))
    env_file = root / "linux.env"
    if "LARP_DATA_LINUX" not in os.environ and env_file.exists():
        for raw in env_file.read_text(errors="replace").splitlines():
            s = raw.strip()
            if s.startswith("LARP_DATA_LINUX="):
                val = s.split("=", 1)[1].strip().strip('"').strip("'")
                data_dir = Path(os.path.expandvars(os.path.expanduser(val)))
                break
    return data_dir


def append_lab_run(root: Path, run_record: dict) -> Path:
    data_dir = resolve_data_dir(root)
    data_dir.mkdir(parents=True, exist_ok=True)
    lab_path = data_dir / "lab_runs.json"
    runs: list[dict] = []
    if lab_path.exists():
        try:
            loaded = json.loads(lab_path.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                runs = loaded
        except Exception:
            runs = []
    runs.insert(0, run_record)
    lab_path.write_text(json.dumps(runs[:50], indent=2), encoding="utf-8")
    return lab_path


def update_status_fps(overall: dict, path_label: str) -> None:
    """Record the latest run in the local progress file
    ($XDG_STATE_HOME/vodka-linux-amd/milestones.json).
    Best effort: never fails the benchmark."""
    state_home = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local" / "state")
    path = state_home / "vodka-linux-amd" / "milestones.json"
    try:
        state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        fps = state.setdefault("fps", {})

        def fmt(v):
            return None if v is None else f"{v:.1f}"

        fps["latest"] = fmt(overall.get("avg_fps"))
        fps["latest_low1"] = fmt(overall.get("p1_low_fps"))
        fps["latest_low01"] = fmt(overall.get("p01_low_fps"))
        fps["latest_path"] = path_label
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    except (OSError, ValueError) as e:
        print(f"warning: could not update status file {path}: {e}", file=sys.stderr)


def mango_split(mango_dir: Path, marks: dict[str, dict[Path, int]], min_secs: float) -> dict:
    """Pick the MangoHud CSV with the most in-world rows and split it by the
    file sizes taken at each phase start ("static", "spin", "roam") and at
    the end of the measured window ("end")."""
    if "static" not in marks:
        return {"why": "the measured window never started (no world entry)"}
    best: dict = {}
    for csv_path in sorted(mango_dir.glob("*.csv")):
        try:
            log = pw.read_mangohud(csv_path)
        except OSError:
            continue
        if log is None:
            continue
        # A file made after a mark started after it: all its rows follow it.
        pts: list[tuple[str, int | None]] = [
            (ph, marks[ph].get(csv_path, 0)) for ph in ("static", "spin", "roam", "end") if ph in marks
        ]
        if pts[-1][0] != "end":
            pts.append(("end", None))
        overall = pw.frames_between(log, pts[0][1] or 0, pts[-1][1])
        if len(overall) > len(best.get("overall", [])):
            phases = {pts[i][0]: pw.frames_between(log, pts[i][1] or 0, pts[i + 1][1]) for i in range(len(pts) - 1)}
            best = {"csv": csv_path.name, "log": log, "overall": overall, "phases": phases,
                    "start": pts[0][1] or 0, "end": pts[-1][1]}
    if not best:
        return {"why": "MangoHud wrote no in-world frames"}
    secs = pw.span_secs(best["overall"])
    best["span_secs"] = round(secs, 3)
    best["overall_ok"] = secs >= min_secs and len(best["overall"]) >= 2
    if not best["overall_ok"]:
        best["why"] = f"{len(best['overall'])} in-world MangoHud frames over {secs:.1f} s (needs {min_secs:.0f} s)"
    return best


def roam_sticks(kind: str, t: float) -> tuple[int, int]:
    """(left stick Y, right stick X) for the walk-around phase: walk forward
    7 s, turn the camera 2 s, stand 3 s, so the character keeps moving under
    control and stays near the start."""
    if kind == "spin":
        return 0, 22000
    if kind == "still":
        return 0, 0
    cyc = t % 12.0
    return (-30000 if cyc < 7.0 else 0), (14000 if 7.0 <= cyc < 9.0 else 0)


def no_device_hint() -> str:
    return (
        "error: the layer has no host D3D12 device ('host device: no D3D12 device'), so FSR, ray tracing and the "
        "copies back cannot run. Wine's builtin d3d12 was loaded instead of vkd3d-proton: the DLL overrides need "
        "d3d12=n;d3d12core=n and the prefix's system32 d3d12.dll/d3d12core.dll must be vkd3d-proton's "
        "(set VKD3D_DLL_DIR, or bootstrap the prefix with Proton's own script)."
    )


def main() -> int:
    args = parse_args()
    root = Path(__file__).resolve().parent.parent
    run_sh = root / "scripts" / "run-linux.sh"
    log_path = Path(args.log)
    log_path.write_text("", encoding="utf-8")

    pad = UInputDevice(
        "Microsoft X-Box 360 pad",
        0x045E,
        0x028E,
        [BTN_SOUTH, BTN_EAST, BTN_START],
        [ABS_X, ABS_Y, ABS_RX, ABS_RY],
    )
    kbd = UInputDevice("VODKA AutoBench Keyboard", 0x1234, 0x5678, [KEY_ESC, KEY_ENTER, KEY_F9, KEY_F10], [])

    env = os.environ.copy()
    env.pop("FSR_WATERMARK", None)
    env.pop("FSR_FG_WATERMARK", None)
    # World entry and frame statistics are reported at info level.
    env.setdefault("LARP_LOG", "info")
    env["LARP_FRAME_RATE"] = str(args.fps_cap)
    env["LARP_UPSCALER"] = args.upscaler
    env["LARP_UPSCALER_SCALE"] = scale_for_mode(args.mode)
    env["LARP_FRAME_GENERATION"] = args.fg
    if args.fg != "off":
        env["LARP_FRAME_GENERATOR"] = args.fg_backend
    if not args.no_overlay:
        env.setdefault("LARP_PERF_OVERLAY", "1")
    if args.preset == "portwatch-rt":
        env.pop("RADEONVI_UPSCALER_SCALE", None)
        env["LARP_RT"] = "hardware"
        env["LARP_STREAM_THIN"] = "off"
        env["LARP_D3D12_DRED"] = "0"

    cap_dir: Path | None = None
    if args.capture_screenshots:
        cap_dir = Path(tempfile.mkdtemp(prefix="vodka_cap_", dir="/tmp"))
        env["LARP_CAPTURE"] = "Z:" + str(cap_dir).replace("/", "\\")
        env["LARP_CAPTURE_FULLRES"] = "1"
        env["LARP_CAPTURE_ON_DEMAND"] = "1"

    res_flags = [args.res] if args.res.startswith("--") else ["--resolution", args.res]
    cmd = [str(run_sh), *res_flags, args.hdr, "--log", str(log_path)]
    if args.aniso is not None:
        cmd.extend(["--aniso", args.aniso])
    if args.profile:
        cmd.append("--card-times")
    if args.gamescope:
        cmd.append("--gamescope")

    mango_tmp = None
    mango_dir: Path | None = None
    if args.frames:
        mango_tmp = tempfile.TemporaryDirectory(prefix="vodka_mango_")
        mango_dir = Path(mango_tmp.name)
        config = mango_dir / "MangoHud.conf"
        extra = f"\noutput_folder={mango_dir}\nautostart_log=1\nlog_interval=0\n"
        if not args.portwatch_evidence:
            # A/B runs: log every frame without drawing MangoHud's HUD.
            extra += "no_display\n"
        config.write_text((root / "config" / "mangohud.conf").read_text(encoding="utf-8") + extra, encoding="utf-8")
        env.pop("MANGOHUD_CONFIG", None)
        env["MANGOHUD_CONFIGFILE"] = str(config)
        cmd.append("--hud")
    if args.portwatch_evidence:
        env["LARP_CAPTURE_SCENE"] = "0"
        env["LARP_PERF_OVERLAY"] = "1"

    started_at = int(time.time())
    print(f"==> Starting auto-bench (preset={args.preset}): {' '.join(cmd)}")
    if args.roam_secs:
        print(f"==> Session: {args.settle_secs}s static + {args.spin_secs}s spin + {args.roam_secs}s {args.roam} in the world")
    proc = subprocess.Popen(cmd, env=env, start_new_session=True)

    gpu = pw.GpuSampler()
    ram = pw.ProcessRamSampler(args.exe_name, session=proc.pid)
    samples: list[dict] = []
    last_sample = 0.0
    static_lines: list[str] = []
    spin_lines: list[str] = []
    roam_lines: list[str] = []
    pipelines_ready = False
    pipelines_drained = False
    phases_built_at: float | None = None
    in_world = False
    last_status = time.monotonic()
    last_tap = 0.0
    pos = 0
    phase = "boot"
    phase_start = time.monotonic()
    start = phase_start
    warm_ready_at: float | None = None
    exit_code = 0
    fatal = ""
    static_cap_done = False
    spin_cap_done = False
    roam_cap_done = False
    last_sticks = (0, 0)
    marks: dict[str, dict[Path, int]] = {}
    phase_times: dict[str, float] = {}

    def mark(name: str, at: float) -> None:
        phase_times[name] = round(at - start, 2)
        if mango_dir is not None:
            sizes: dict[Path, int] = {}
            for p in mango_dir.glob("*.csv"):
                try:
                    sizes[p] = p.stat().st_size
                except OSError:
                    pass
            marks[name] = sizes

    try:
        while True:
            if proc.poll() is not None:
                exit_code = proc.returncode or 0
                print(f"==> Game exited early with code {exit_code}")
                break

            now = time.monotonic()
            if phase == "boot" and now - start > args.timeout:
                print(f"==> Timeout ({args.timeout}s) waiting for world entry")
                break

            if now - last_sample >= 1.0:
                last_sample = now
                samples.append({"t": round(now - start, 2), "phase": phase, **gpu.sample(), **ram.sample()})

            if log_path.exists():
                with log_path.open("r", encoding="utf-8", errors="replace") as f:
                    f.seek(pos)
                    chunk = f.read()
                    pos = f.tell()
            else:
                chunk = ""

            for line in chunk.splitlines():
                if NO_HOST_DEVICE in line:
                    fatal = "no host D3D12 device"
                if not pipelines_drained and any(s in line for s in PIPELINES_DRAINED):
                    pipelines_drained = True
                    print(f"[{now - start:6.1f}s] Startup pipeline queue drained.")
                if phases_built_at is None and PIPELINES_PHASES in line:
                    phases_built_at = now
                if m := FPS_RE.search(line):
                    draws = int(m.group("draws"))
                    if draws >= 1000 and not in_world:
                        in_world = True
                        # The measured window starts once startup compilation
                        # is over, so its bursts stay out of the 1%/0.1% lows.
                        phase = "warm"
                        phase_start = now
                        phase_times["world"] = round(now - start, 2)
                        print(f"[{now - start:6.1f}s] Entered world ({draws} draws/frame).")
                if phase == "static":
                    static_lines.append(line)
                elif phase == "spin":
                    spin_lines.append(line)
                elif phase == "roam":
                    roam_lines.append(line)

            if fatal:
                print(no_device_hint(), file=sys.stderr)
                break

            if not pipelines_ready and (
                pipelines_drained
                or (phases_built_at is not None and now - phases_built_at >= DRAIN_WAIT_SECS)
            ):
                pipelines_ready = True
                print(f"[{now - start:6.1f}s] Pipelines ready; tapping A/Enter to enter world...")

            if phase == "warm" and (pipelines_drained or now - phase_start >= DRAIN_WAIT_SECS):
                if warm_ready_at is None:
                    warm_ready_at = now
                    if not pipelines_drained:
                        print(f"[{now - start:6.1f}s] No drained line {DRAIN_WAIT_SECS:.0f}s after world entry; measuring anyway.")
                    if args.warmup_secs:
                        print(f"[{now - start:6.1f}s] Warming up {args.warmup_secs:.0f}s before measuring...")
                if now - warm_ready_at >= args.warmup_secs:
                    phase = "static"
                    phase_start = now
                    mark("static", now)
                    print(f"[{now - start:6.1f}s] Starting {args.settle_secs}s static baseline...")

            if pipelines_ready and not in_world and now - last_tap >= 2.5:
                pad.tap_key(BTN_SOUTH, 0.1)
                kbd.tap_key(KEY_ENTER, 0.1)
                last_tap = now

            if phase == "boot" and now - last_status >= 15.0:
                print(f"[{now - start:6.1f}s] Waiting (pipelines_ready={pipelines_ready}, in_world={in_world})...")
                last_status = now
            elif phase == "static":
                if cap_dir and not static_cap_done and now - phase_start >= args.settle_secs / 2.0:
                    (cap_dir / "now").touch()
                    static_cap_done = True
                    print(f"[{now - start:6.1f}s] Triggered static 4K screenshot capture...")
                if now - phase_start >= args.settle_secs:
                    phase = "spin"
                    phase_start = now
                    mark("spin", now)
                    print(f"[{now - start:6.1f}s] Starting {args.spin_secs}s 360° camera-spin phase (ABS_RX=22000)...")
                    for step in (6000, 14000, 22000):
                        pad.set_abs(ABS_RX, step)
                        time.sleep(0.05)
            elif phase == "spin":
                if cap_dir and not spin_cap_done and now - phase_start >= args.spin_secs / 2.0:
                    (cap_dir / "now").touch()
                    spin_cap_done = True
                    print(f"[{now - start:6.1f}s] Triggered camera-spin 4K screenshot capture...")
                if now - phase_start >= args.spin_secs:
                    pad.set_abs(ABS_RX, 0)
                    print(f"[{now - start:6.1f}s] Camera-spin complete.")
                    if args.roam_secs <= 0:
                        mark("end", now)
                        break
                    phase = "roam"
                    phase_start = now
                    last_status = now
                    mark("roam", now)
                    print(f"[{now - start:6.1f}s] Starting {args.roam_secs}s {args.roam} phase...")
                else:
                    pad.set_abs(ABS_RX, 22000)
            elif phase == "roam":
                t = now - phase_start
                if cap_dir and not roam_cap_done and t >= args.roam_secs / 2.0:
                    (cap_dir / "now").touch()
                    roam_cap_done = True
                    print(f"[{now - start:6.1f}s] Triggered walk-around 4K screenshot capture...")
                if t >= args.roam_secs:
                    pad.set_abs(ABS_Y, 0)
                    pad.set_abs(ABS_RX, 0)
                    mark("end", now)
                    print(f"[{now - start:6.1f}s] Session complete.")
                    break
                sticks = roam_sticks(args.roam, t)
                if sticks != last_sticks:
                    pad.set_abs(ABS_Y, sticks[0])
                    pad.set_abs(ABS_RX, sticks[1])
                    last_sticks = sticks
                if now - last_status >= 30.0:
                    print(f"[{now - start:6.1f}s] {args.roam}: {t:.0f}/{args.roam_secs}s")
                    last_status = now

            time.sleep(0.25)
    finally:
        if "static" in phase_times and "end" not in phase_times:
            mark("end", time.monotonic())
        pad.set_abs(ABS_Y, 0)
        pad.set_abs(ABS_RX, 0)
        if proc.poll() is None:
            try:
                os.killpg(proc.pid, signal.SIGTERM)
                proc.wait(timeout=8)
            except Exception:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except Exception:
                    pass
        pad.close()
        kbd.close()

    ended_at = int(time.time())
    run_id = f"lab-{ended_at}-{uuid.uuid4().hex[:6]}"
    saved_shots: list[str] = []
    has_4k_evidence = False
    shot_dir = resolve_data_dir(root) / "screenshots" / run_id
    if cap_dir and cap_dir.exists():
        pngs = sorted(cap_dir.glob("frame-*.png"))
        valid_pngs = []
        dimensions = struct.pack(">II", 3840, 2160)
        for path in pngs:
            with path.open("rb") as fh:
                header = fh.read(24)
            if header[:8] == b"\x89PNG\r\n\x1a\n" and header[16:24] == dimensions:
                valid_pngs.append(path)
        has_4k_evidence = bool(valid_pngs)
        if args.portwatch_evidence:
            pngs = valid_pngs
        if pngs:
            shot_dir.mkdir(parents=True, exist_ok=True)
            for p in pngs:
                dst = shot_dir / p.name
                shutil.copy2(p, dst)
                saved_shots.append(str(dst))
        shutil.rmtree(cap_dir, ignore_errors=True)

    # Per-frame data: the raw MangoHud rows of the measured window are kept
    # (beside the report, or in the evidence folder).
    split: dict = {}
    raw_frames_path = ""
    if mango_dir is not None:
        split = mango_split(mango_dir, marks, args.min_frame_secs)
        if split.get("log") is not None and split.get("overall"):
            if args.portwatch_evidence:
                raw = shot_dir / "mangohud-frames.csv"
            else:
                raw = Path(args.report).with_name(Path(args.report).stem + ".mangohud.csv")
            raw.parent.mkdir(parents=True, exist_ok=True)
            raw.write_bytes(split["log"].preamble + split["log"].payload(split["start"], split["end"]))
            raw_frames_path = str(raw)
        if split.get("why"):
            print(f"warning: per-frame statistics unavailable: {split['why']}", file=sys.stderr)
    frame_stats: dict[str, dict] = {}
    if split.get("overall_ok"):
        frame_stats["overall"] = pw.frame_stats([f.ms for f in split["overall"]])
        for ph, fr in split["phases"].items():
            if fr:
                frame_stats[ph] = pw.frame_stats([f.ms for f in fr])
    mango_mem = pw.mango_memory(split.get("overall") or [])
    mango: dict = {}
    if split.get("overall_ok"):
        fo = frame_stats["overall"]
        mango = {
            "duration_secs": split["span_secs"],
            "frames": fo["frames"],
            "avg_fps": fo["avg_fps"],
            "avg_ms": fo["avg_ms"],
            "p1_low_fps": fo["p1_low_fps"],
            "p01_low_fps": fo["p01_low_fps"],
            "path": raw_frames_path,
        }
    if mango_tmp is not None:
        mango_tmp.cleanup()

    static_sum = merge_frames(summarize_phase(static_lines), frame_stats.get("static"))
    spin_sum = merge_frames(summarize_phase(spin_lines), frame_stats.get("spin"))
    roam_sum = merge_frames(summarize_phase(roam_lines), frame_stats.get("roam")) if args.roam_secs else None
    # Combined performance summary across the measured window
    overall = merge_frames(summarize_phase(static_lines + spin_lines + roam_lines), frame_stats.get("overall"))

    health = parse_log_health(log_path)
    requested = {"--4k": "3840x2160", "--1440p": "2560x1440"}.get(args.res, args.res)
    actual = health["output_size"]
    if actual and actual != requested:
        print(f"warning: requested {requested}, swap chain used {actual}", file=sys.stderr)
        has_4k_evidence = False
    hw = detect_hardware(root=root, log_health=health)
    git_meta = _detect_git_meta(root)
    meta = collect_meta(root, env, health, hw, git_meta)
    log_text = log_path.read_text(encoding="utf-8", errors="replace") if log_path.exists() else ""
    conformance = pw.portwatch_conformance(log_text, args.preset) if args.preset == pw.PORTWATCH_PRESET else None

    t_static, t_end, t_world = phase_times.get("static"), phase_times.get("end"), phase_times.get("world")
    gpu_window = pw.summarize_samples(samples, t_static, t_end) if t_static is not None else {}
    gpu_run = pw.summarize_samples(samples)
    memory = pw.memory_for_report(gpu_window, mango_mem)
    memory["vram_total_gib"] = round(gpu.vram_total_mb / 1024.0, 2) if gpu.vram_total_mb else None
    measured_secs = round(t_end - t_static, 1) if t_static is not None and t_end is not None else 0.0
    in_world_secs = round(t_end - t_world, 1) if t_world is not None and t_end is not None else 0.0

    frame_log: dict | None = None
    if args.portwatch_evidence:
        if not conformance or not conformance["ok"]:
            frame_log = {"ok": False, "why": "the run does not follow PortWatch's settings rule: "
                         + "; ".join((conformance or {}).get("failures", []))}
        elif not split.get("overall_ok"):
            frame_log = {"ok": False, "why": split.get("why") or "no MangoHud frames"}
        else:
            frame_log = pw.export_presentmon(split["overall"], shot_dir / "portwatch-frames.csv", args.exe_name)

    problems: list[str] = []
    if args.portwatch_evidence:
        if not mango:
            problems.append(split.get("why") or "no in-world MangoHud frames")
        if actual and actual != requested:
            problems.append(f"unexpected swap chain size {actual}")
        if not saved_shots:
            problems.append("no 3840x2160 screenshots")
        if args.hdr == "--hdr" and not health["hdr_active"]:
            problems.append("HDR10 swap chain not active")
        if health["untranslated_shaders"]:
            problems.append(f"{health['untranslated_shaders']} untranslated shader(s)")
        if not (static_sum["samples"] and spin_sum["samples"]):
            problems.append("no in-world frame-rate windows in the static or spin phase")
        if exit_code != 0:
            problems.append(f"the game exited with code {exit_code}")
        if fatal:
            problems.append(fatal)
        if conformance and not conformance["ok"]:
            problems += [f"PortWatch rule: {f}" for f in conformance["failures"]]
        elif frame_log and not frame_log.get("ok"):
            problems.append(f"frame log: {frame_log.get('why')}")
        if args.evidence_minutes and measured_secs < args.evidence_minutes * 60 - 2:
            problems.append(f"{measured_secs:.0f} s measured in the world, {args.evidence_minutes * 60:.0f} s asked")
    evidence_ok = not problems
    if frame_log and frame_log.get("ok") and not evidence_ok:
        # Evidence that fails a check is not exported.
        Path(frame_log["path"]).unlink(missing_ok=True)
        frame_log = {"ok": False, "why": "the evidence run failed: " + "; ".join(problems), "exe_name": frame_log.get("exe_name")}

    portwatch = {
        "exe_name": args.exe_name,
        "conformance": conformance,
        "frame_log": frame_log,
        "in_world_secs": in_world_secs,
        "measured_secs": measured_secs,
        "full_weight": in_world_secs >= pw.FULL_WEIGHT_SECS,
        "evidence_minutes": args.evidence_minutes,
        "roam": args.roam if args.roam_secs else None,
    }

    report = {
        "run_id": run_id,
        "preset": args.preset,
        "repo_url": git_meta["repo_url"],
        "git_commit": git_meta["git_commit"],
        "git_branch": git_meta["git_branch"],
        "git_dirty": git_meta["git_dirty"],
        "res": args.res,
        "hdr": args.hdr,
        "upscaler": args.upscaler,
        "mode": args.mode,
        "fg": args.fg,
        "fg_backend": args.fg_backend,
        "fps_cap": args.fps_cap,
        "aniso_override": args.aniso,
        "overlay": not args.no_overlay,
        "in_world": in_world,
        "fatal": fatal,
        "screenshots": saved_shots,
        "hardware": hw,
        "health": health,
        "meta": meta,
        "mangohud": mango,
        "frames_path": raw_frames_path,
        "overall": overall,
        "static": static_sum,
        "spin": spin_sum,
        "roam": roam_sum,
        "frames": frame_stats,
        "memory": memory,
        "gpu": gpu_window,
        "gpu_run": gpu_run,
        "session": {"phase_times": phase_times, "settle_secs": args.settle_secs, "spin_secs": args.spin_secs,
                    "roam_secs": args.roam_secs, "warmup_secs": args.warmup_secs},
        "portwatch": portwatch,
        "evidence_problems": problems,
        "gpu_samples": samples,
    }
    Path(args.report).write_text(json.dumps(report, indent=2), encoding="utf-8")

    if not evidence_ok:
        print("error: PortWatch evidence refused: " + "; ".join(problems), file=sys.stderr)
    if in_world and evidence_ok:
        performance = overall
        lab_log = log_path
        if args.portwatch_evidence:
            lab_log = shot_dir / "play.log"
            shutil.copy2(log_path, lab_log)
        lab_record = {
            "id": run_id,
            "started_at": started_at,
            "ended_at": ended_at,
            "preset": args.preset,
            "layer_version": health["build_id"],
            "repo_url": git_meta["repo_url"],
            "git_commit": git_meta["git_commit"],
            "git_branch": git_meta["git_branch"],
            "git_dirty": git_meta["git_dirty"],
            "hardware": hw,
            "meta": meta,
            "settings_summary": {
                "console": "series-x",
                "resolution": {"3840x2160": "4K (3840x2160)", "2560x1440": "1440p (2560x1440)"}.get(actual or requested, actual or requested),
                "display": "HDR10" if health["hdr_active"] else "SDR",
                "upscaler": f"{args.upscaler.upper()} {args.mode.title()}",
                "frame_gen": f"{args.fg_backend.upper()} ({args.fg})" if args.fg != "off" else "Off",
                "ray_tracing": "HW-RT" if health["rt_on"] else "Off",
            },
            "performance": {
                "source": "mangohud-frames" if mango else "vodka-autobench",
                "lows_source": performance.get("lows_source"),
                "session_duration_secs": mango.get("duration_secs", measured_secs or ended_at - started_at),
                "in_world_secs": in_world_secs,
                "avg_fps": performance["avg_fps"],
                "p1_low_fps": performance["p1_low_fps"],
                "p01_low_fps": performance["p01_low_fps"],
                "min_fps": overall["min_fps"],
                "max_fps": overall["max_fps"],
                "avg_frametime_ms": performance["avg_ms"],
                "cpu_submit_ms": overall["avg_prep_ms"],
                "avg_draws_per_frame": overall["avg_draws"],
                "frame_stability": {k: performance.get(k) for k in (
                    "delta_p95_ms", "delta_max_ms", "spikes_50", "spikes_100", "worst_ms", "worst_at_secs", "cov")},
                "static": static_sum,
                "spin": spin_sum,
                "roam": roam_sum,
            },
            "memory": memory,
            "stability": {
                "exit_code": exit_code,
                "critical_errors": health["critical_errors"],
                "untranslated_shaders": health["untranslated_shaders"],
                "quad_mask_missing": health["quad_mask_missing"],
            },
            "portwatch": portwatch,
            "attachments": {
                "screenshots": saved_shots,
                "has_4k_evidence": has_4k_evidence,
            },
            "log_path": str(lab_log),
        }
        if mango:
            lab_record["attachments"]["mangohud"] = mango
        if frame_log and frame_log.get("ok"):
            lab_record["attachments"]["portwatch_frames"] = frame_log["path"]
        update_status_fps(performance, os.environ.get("VODKA_BACKEND", "wine+vkd3d"))
        # Experiment harnesses set VODKA_LAB_RECORD=0 so A/B runs do not push the
        # user's real PortWatch runs out of the 50-entry history.
        if os.environ.get("VODKA_LAB_RECORD", "1") != "0":
            lab_path = append_lab_run(root, lab_record)
            print(f"==> Saved Lab Run {run_id} to {lab_path}")
        else:
            print(f"==> Lab run {run_id} not recorded (VODKA_LAB_RECORD=0)")

    print("==> Auto-Bench Report:")
    print(json.dumps({k: v for k, v in report.items() if k != "gpu_samples"}, indent=2))
    if frame_log and frame_log.get("ok"):
        print(f"==> PortWatch frame log: {frame_log['path']} (Application={frame_log['exe_name']}); "
              "submit it with a report at https://portwatch-vi.xyz/lab/#report")
        for w in frame_log.get("warnings", []):
            print(f"    note: {w}")
    return 0 if in_world and evidence_ok else 1


if __name__ == "__main__":
    sys.exit(main())
