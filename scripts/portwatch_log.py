#!/usr/bin/env python3
"""PortWatch Lab evidence helpers for VODKA Linux + AMD.

Shared by scripts/auto-bench.py, scripts/ab-bench.py, scripts/verify-log.sh
and the launcher. Standard library only.

- Reads MangoHud per-frame CSV logs (system-info preamble, then a lowercase
  header with `frametime` and `elapsed`).
- Writes a PresentMon-style frame-time log that the PortWatch Lab
  (https://portwatch-vi.xyz/lab/) accepts: header on line 1 with
  `Application` and `MsBetweenPresents`, plain comma-separated cells.
- Checks a frame-time log the way the Lab does (port of lab-hardware.js
  parseFrameLog/frameStats and the API's readLog): at least 300 frames and
  60 s, the process name contains the build's exe_name, generated frames at
  most 1 %, near-constant frame times flagged.
- Checks a game log for PortWatch conformance of the `portwatch-rt` preset:
  3840x2160 output from 2560x1440 with FSR Quality, hardware ray tracing on,
  no frame generation, zero critical errors.
- Frame statistics for A/B work: true 1 % / 0.1 % lows from every frame,
  frame-to-frame deltas, spike counts, the worst frame's time.
- 1 Hz samplers for GPU memory (VRAM/GTT from /sys/class/drm), GPU
  temperature and clock, and the game process's resident memory.

Command line:
  portwatch_log.py export MANGOHUD.csv -o portwatch-frames.csv [--exe-name vodka.exe]
  portwatch_log.py check FRAME_LOG.csv [--exe-name vodka.exe]
  portwatch_log.py stats MANGOHUD.csv
  portwatch_log.py conform PLAY.log [--preset portwatch-rt]
  portwatch_log.py form MANGOHUD.csv [--log PLAY.log] [--skip-secs N]
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path

# lab-hardware.js LOG_RULE.
LOG_MIN_FRAMES = 300
LOG_MIN_SECONDS = 60.0
LOG_MAX_FRAMES = 200_000
# A log with more than this share of generated frames is refused.
GENERATED_MAX = 0.01
# A coefficient of variation below this is flagged as suspiciously smooth.
COV_FLAG = 0.015
# Reports under five minutes in the world count half.
FULL_WEIGHT_SECS = 300.0
# The process name PortWatch matches against a build's exe_name. vodka.exe
# is the presenting process under Proton (and the name the upstream vodka
# builds use). Override with --exe-name or PORTWATCH_EXE_NAME when the build
# is nominated with another name.
DEFAULT_EXE_NAME = "vodka.exe"

ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")

# Lines that make a run invalid. Keep in sync with critical_pattern in
# scripts/verify-log.sh (POSIX ERE: no \d, no lazy quantifiers).
CRITICAL_PATTERN = (
    r"ACO ERROR|GPUVM|device[ _](removed|lost|hung)|0x887A0005|sparse residency|unhandled exception|panic!"
    r"|host device: no D3D12 device|no D3D12 enhanced barriers|is no ID3D12Device10"
    r"|copies back: .*stopping|not transcribed; stopping|Unknown interface query"
    r"|host ray tracing: a pass of ours does not compile"
)
CRITICAL_RE = re.compile(CRITICAL_PATTERN, re.IGNORECASE)

# Frame generation made or running (FSR context, any generator switched on,
# FG inputs seen). The startup summary line "frame generation off at the
# start" does not match.
FG_ACTIVE_RE = re.compile(
    r"FSR frame generation: context made|frame generation: on, [1-9]|frame generation: the first frame with inputs"
)

PORTWATCH_PRESET = "portwatch-rt"
PORTWATCH_OUTPUT = "3840x2160"
PORTWATCH_RENDER = "2560x1440"
QUALITY_SCALE = 2.0 / 3.0


# ---------------------------------------------------------------------------
# MangoHud CSV
# ---------------------------------------------------------------------------


@dataclass
class Frame:
    """One MangoHud row: its byte offset in the file, elapsed ns since the
    log started, frame time in ms, and GPU-wide VRAM, system RAM and the
    process's resident memory (GiB, None where the column is missing)."""

    off: int
    ns: int
    ms: float
    vram_gib: float | None = None
    ram_gib: float | None = None
    rss_gib: float | None = None


@dataclass
class MangoLog:
    preamble: bytes
    header: list[str]
    frames: list[Frame]
    body_start: int
    raw: bytes

    def payload(self, start: int = 0, end: int | None = None) -> bytes:
        """Raw complete rows whose offsets lie in [start, end)."""
        lo = max(start, self.body_start)
        rows = [f for f in self.frames if f.off >= lo and (end is None or f.off < end)]
        if not rows:
            return b""
        last_end = self.raw.find(b"\n", rows[-1].off)
        return self.raw[rows[0].off:last_end + 1]


def _cell_float(row: list[str], idx: int | None) -> float | None:
    if idx is None or idx >= len(row):
        return None
    try:
        v = float(row[idx])
    except ValueError:
        return None
    return v if math.isfinite(v) else None


def read_mangohud(path: Path) -> MangoLog | None:
    """Parse a MangoHud CSV log. Returns None if no `frametime`/`elapsed`
    header is found. A trailing partial row (game killed mid-write) is
    dropped."""
    raw = Path(path).read_bytes()
    pos = 0
    header: list[str] | None = None
    while pos < len(raw):
        nl = raw.find(b"\n", pos)
        if nl < 0:
            break
        cells = [c.strip() for c in raw[pos:nl].decode("utf-8", errors="replace").rstrip("\r").split(",")]
        pos = nl + 1
        if {"frametime", "elapsed"} <= set(cells):
            header = cells
            break
    if header is None:
        return None
    body_start = pos
    col = {name: i for i, name in enumerate(header)}
    ft, el = col["frametime"], col["elapsed"]
    vram, ram, rss = col.get("gpu_vram_used"), col.get("ram_used"), col.get("process_rss")
    frames: list[Frame] = []
    while pos < len(raw):
        nl = raw.find(b"\n", pos)
        if nl < 0:
            break
        row = raw[pos:nl].decode("utf-8", errors="replace").rstrip("\r").split(",")
        try:
            ms = float(row[ft])
            ns = int(float(row[el]))
        except (ValueError, IndexError):
            pos = nl + 1
            continue
        if ms > 0 and math.isfinite(ms) and ns >= 0:
            frames.append(Frame(pos, ns, ms, _cell_float(row, vram), _cell_float(row, ram), _cell_float(row, rss)))
        pos = nl + 1
    return MangoLog(raw[:body_start], header, frames, body_start, raw)


def frames_between(log: MangoLog, start: int = 0, end: int | None = None) -> list[Frame]:
    """Frames whose byte offsets lie in [start, end). Offsets are file sizes
    taken while the game was running, so they split the log by phase."""
    return [f for f in log.frames if f.off >= start and (end is None or f.off < end)]


def span_secs(frames: list[Frame]) -> float:
    """Wall time the frames cover: the first frame's own time plus the
    elapsed time to the last frame."""
    if not frames:
        return 0.0
    return (frames[-1].ns - frames[0].ns) / 1e9 + frames[0].ms / 1000.0


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------


def percentile(values: list[float], q: float) -> float | None:
    """Linear-interpolated percentile, q in [0, 100]."""
    if not values:
        return None
    s = sorted(values)
    if len(s) == 1:
        return s[0]
    k = (len(s) - 1) * q / 100.0
    lo = math.floor(k)
    hi = min(lo + 1, len(s) - 1)
    return s[lo] + (s[hi] - s[lo]) * (k - lo)


def lab_frame_stats(times: list[float], kinds: str = "") -> dict | None:
    """Port of lab-hardware.js frameStats(): what the Lab computes from a log
    (same rounding)."""
    n = len(times)
    if not n:
        return None
    total = sum(times)
    worst = sorted(times, reverse=True)[: max(1, n // 100)]
    mean = total / n
    sd = math.sqrt(sum((t - mean) ** 2 for t in times) / n)
    said = sum(1 for k in kinds if k in "ag")
    made = kinds.count("g")
    return {
        "frames": n,
        "seconds": round(total / 100) / 10,
        "avg": round((1000 * n / total) * 10) / 10,
        "low1": round((1000 * len(worst) / sum(worst)) * 10) / 10,
        "cov": round((sd / mean) * 1000) / 1000,
        "generated": round((made / said) * 1000) / 1000 if said else 0,
    }


def frame_stats(times: list[float]) -> dict:
    """Frame-rate and stability numbers from per-frame times (ms)."""
    n = len(times)
    if not n:
        return {}
    total = sum(times)
    slowest = sorted(times, reverse=True)
    low1 = slowest[: max(1, n // 100)]
    low01 = slowest[: max(1, n // 1000)]
    deltas = [abs(b - a) for a, b in zip(times, times[1:])]
    worst_idx = max(range(n), key=times.__getitem__)
    mean = total / n
    sd = math.sqrt(sum((t - mean) ** 2 for t in times) / n)
    p99 = percentile(times, 99.0)
    p999 = percentile(times, 99.9)
    return {
        "frames": n,
        "duration_secs": round(total / 1000.0, 3),
        "avg_fps": round(1000.0 * n / total, 2),
        "avg_ms": round(mean, 3),
        "median_ms": round(statistics.median(times), 3),
        # Average of the slowest 1 % / 0.1 % of frames, as fps (PortWatch's
        # and CapFrameX's "1% low" definition).
        "p1_low_fps": round(1000.0 * len(low1) / sum(low1), 2),
        "p01_low_fps": round(1000.0 * len(low01) / sum(low01), 2),
        # Percentile frame times as fps (MangoHud's fps_metrics style).
        "p99_ms": round(p99, 3) if p99 is not None else None,
        "p999_ms": round(p999, 3) if p999 is not None else None,
        "p1_pct_fps": round(1000.0 / p99, 2) if p99 else None,
        "p01_pct_fps": round(1000.0 / p999, 2) if p999 else None,
        "worst_ms": round(times[worst_idx], 3),
        "worst_at_secs": round(sum(times[:worst_idx]) / 1000.0, 3),
        "delta_median_ms": round(statistics.median(deltas), 3) if deltas else 0.0,
        "delta_p95_ms": round(percentile(deltas, 95.0), 3) if deltas else 0.0,
        "delta_max_ms": round(max(deltas), 3) if deltas else 0.0,
        "spikes_50": sum(1 for t in times if t > 50.0),
        "spikes_100": sum(1 for t in times if t > 100.0),
        "cov": round(sd / mean, 4),
        "lows_source": "frames",
    }


def mango_memory(frames: list[Frame]) -> dict:
    """GPU-wide VRAM, system RAM and process RSS (GiB) seen by MangoHud."""
    out: dict = {}
    for key, name in (("vram_gib", "vram"), ("ram_gib", "system_ram"), ("rss_gib", "process_ram")):
        vals = [getattr(f, key) for f in frames if getattr(f, key) is not None]
        vals = [v for v in vals if v > 0]
        if vals:
            out[f"{name}_peak_gib"] = round(max(vals), 3)
            out[f"{name}_median_gib"] = round(statistics.median(vals), 3)
    return out


def slope_per_min(points: list[tuple[float, float]]) -> float | None:
    """Least-squares slope of (seconds, value) points, per minute."""
    if len(points) < 3:
        return None
    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    mx, my = statistics.fmean(xs), statistics.fmean(ys)
    den = sum((x - mx) ** 2 for x in xs)
    if den <= 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den * 60.0


# ---------------------------------------------------------------------------
# PresentMon-style export and the Lab's own check
# ---------------------------------------------------------------------------

PRESENTMON_HEADER = "Application,TimeInSeconds,MsBetweenPresents,FrameType"


def safe_app_name(name: str) -> str:
    """The Lab splits rows on ',' without quoting: keep the name plain."""
    name = re.sub(r"[,\r\n\"]", "", name or "").strip()
    return name or DEFAULT_EXE_NAME


def presentmon_csv(frames: list[Frame], app: str) -> str:
    """A PresentMon-style CSV: header on line 1, one row per presented frame.
    FrameType is `Application` (rendered by the game): frame generation is
    verified off from the game log before export."""
    app = safe_app_name(app)
    if not frames:
        return PRESENTMON_HEADER + "\n"
    t0 = frames[0].ns
    first = frames[0].ms / 1000.0
    lines = [PRESENTMON_HEADER]
    for f in frames:
        lines.append(f"{app},{(f.ns - t0) / 1e9 + first:.6f},{f.ms:.4f},Application")
    return "\n".join(lines) + "\n"


def parse_frame_log(text: str, file_name: str = "") -> dict:
    """Port of lab-hardware.js parseFrameLog() for CSV and CapFrameX JSON.
    Raises ValueError with the Lab's reason where the browser would throw."""
    times: list[float] = []
    kinds: list[str] = []
    app = ""

    def add(v, kind: str = "?") -> None:
        try:
            v = float(v)
        except (TypeError, ValueError):
            return
        if math.isfinite(v) and 0 < v < 5000 and len(times) < LOG_MAX_FRAMES:
            times.append(round(v * 100) / 100)
            kinds.append(kind)

    trimmed = text.strip()
    if re.search(r"benchmark completed", trimmed, re.IGNORECASE) and re.search(r"Average framerate", trimmed):
        raise ValueError("This is MSI Afterburner's benchmark summary, not a frame-time log.")
    if trimmed.startswith("{"):
        j = json.loads(trimmed)
        runs = j.get("Runs") or [{}]
        run = (runs[0] or {}).get("CaptureData") or j.get("CaptureData") or {}
        for v in run.get("MsBetweenPresents") or run.get("FrameTimes") or []:
            add(v)
        info = j.get("Info") or {}
        app = info.get("ProcessName") or info.get("GameName") or ""
    else:
        rows = re.split(r"\r?\n", trimmed)
        head = [h.strip() for h in rows[0].split(",")]
        col = next((head.index(h) for h in ("MsBetweenPresents", "FrameTime", "MsBetweenDisplayChange", "msBetweenPresents") if h in head), -1)
        app_col = next((i for i, h in enumerate(head) if re.fullmatch(r"application|processname", h, re.IGNORECASE)), -1)
        type_col = next((i for i, h in enumerate(head) if re.fullmatch(r"frametype", h, re.IGNORECASE)), -1)
        if col < 0:
            raise ValueError("This file has no frame times in it (no MsBetweenPresents or FrameTime column).")
        for line in rows[1:]:
            cells = line.split(",")
            ftype = (cells[type_col] if 0 <= type_col < len(cells) else "").strip() if type_col >= 0 else ""
            kind = "?" if not ftype else ("a" if re.fullmatch(r"application|notset|unspecified", ftype, re.IGNORECASE) else "g")
            m = re.match(r"\s*[-+]?(\d+\.?\d*|\.\d+)", cells[col]) if col < len(cells) else None
            if m:
                add(m.group(0), kind)
            if not app and app_col >= 0 and app_col < len(cells) and cells[app_col]:
                app = cells[app_col].strip()
    if len(times) < LOG_MIN_FRAMES:
        raise ValueError(f"This log has fewer than {LOG_MIN_FRAMES} frames. Capture at least a minute of play.")
    stats = lab_frame_stats(times, "".join(kinds))
    return {"app": app or file_name, **stats}


def check_frame_log(text: str, exe_name: str | None = DEFAULT_EXE_NAME, file_name: str = "") -> dict:
    """What the Lab decides about a frame-time log (parseFrameLog in the
    browser, then readLog and checkReport on the server). `ok` is whether it
    counts as evidence; `warnings` are flags that do not refuse it outright."""
    try:
        parsed = parse_frame_log(text, file_name)
    except (ValueError, json.JSONDecodeError) as e:
        return {"ok": False, "why": str(e), "stats": None, "warnings": []}
    why = ""
    if parsed["frames"] < LOG_MIN_FRAMES or parsed["seconds"] < LOG_MIN_SECONDS:
        why = (f"it has {parsed['frames']} frames over {parsed['seconds']} seconds; a log needs "
               f"{LOG_MIN_FRAMES} frames and {LOG_MIN_SECONDS:.0f} seconds of play")
    elif exe_name and exe_name.lower() not in str(parsed["app"])[:80].lower():
        why = f"it was recorded from \"{parsed['app'] or 'an unnamed program'}\", not from the build's game process ({exe_name})"
    elif parsed["generated"] > GENERATED_MAX:
        why = f"{parsed['generated'] * 100:.1f} % of its frames are generated (at most 1 %)"
    warnings = []
    if parsed["cov"] < COV_FLAG:
        warnings.append(f"frame times are near-constant (coefficient of variation {parsed['cov']} < {COV_FLAG}); the Lab flags such logs")
    if parsed["seconds"] < FULL_WEIGHT_SECS:
        warnings.append(f"{parsed['seconds']:.0f} s of frames; reports under {FULL_WEIGHT_SECS / 60:.0f} minutes in the world count half")
    return {"ok": not why, "why": why, "stats": parsed, "warnings": warnings}


def export_presentmon(frames: list[Frame], dest: Path, exe_name: str = DEFAULT_EXE_NAME) -> dict:
    """Write the PortWatch frame log and check it as the Lab would. The file
    is only left in place if the check passes."""
    text = presentmon_csv(frames, exe_name)
    verdict = check_frame_log(text, exe_name, dest.name)
    if verdict["ok"]:
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8", newline="\n")
        verdict["path"] = str(dest)
    verdict["exe_name"] = safe_app_name(exe_name)
    return verdict


# ---------------------------------------------------------------------------
# Game log: health and PortWatch conformance
# ---------------------------------------------------------------------------


def clean_lines(text: str) -> list[str]:
    return ANSI_RE.sub("", text).splitlines()


def critical_lines(lines: list[str]) -> list[str]:
    return [line for line in lines if CRITICAL_RE.search(line)]


def env_fixed_settings(lines: list[str]) -> dict[str, str]:
    """The `settings ...; fixed by the environment: k=v (ENV), ...` line."""
    out: dict[str, str] = {}
    for line in lines:
        if "fixed by the environment:" in line:
            tail = line.split("fixed by the environment:", 1)[1]
            for m in re.finditer(r"(\w+)=([^\s,;]+)\s*\((\w+)\)", tail):
                out[m.group(1)] = m.group(2)
    return out


def short_line(line: str, n: int = 160) -> str:
    """A log line without its timestamp, level and target, cut to n chars."""
    return re.sub(r"^\S+Z\s+[A-Z]+\s+\S+:\s*", "", line.strip())[:n]


def _check(checks: list[dict], name: str, ok: bool, detail: str) -> None:
    checks.append({"name": name, "ok": bool(ok), "detail": detail})


def portwatch_conformance(log_text: str, preset: str = PORTWATCH_PRESET) -> dict:
    """PortWatch's settings rule for the RT-on mode, checked from the game
    log: 3840x2160 output rendered at 2560x1440 by FSR Quality, hardware ray
    tracing on, no frame generation of any kind, and no critical errors."""
    lines = clean_lines(log_text)
    checks: list[dict] = []
    if preset != PORTWATCH_PRESET:
        return {"preset": preset, "applicable": False, "ok": False, "checks": [], "failures": [f"preset {preset} is not {PORTWATCH_PRESET}"]}
    fixed = env_fixed_settings(lines)

    output = next((m.group(1) for line in lines if (m := re.search(r"the title's output size this run: (\d+x\d+)", line))), "")
    _check(checks, "output_3840x2160", output == PORTWATCH_OUTPUT, f"output size {output or 'not logged'}")

    fsr_ctx = next((line for line in lines if "FSR: the title's upscaler context made" in line), "")
    max_render = re.search(r"max_render=(\d+x\d+)", fsr_ctx)
    max_upscale = re.search(r"max_upscale=(\d+x\d+)", fsr_ctx)
    upscaler = fixed.get("upscaler", "")
    _check(
        checks,
        "fsr_upscaler",
        bool(fsr_ctx) and upscaler in ("", "fsr") and (max_upscale is None or max_upscale.group(1) == PORTWATCH_OUTPUT),
        f"FSR context {'made' if fsr_ctx else 'not made'}; upscaler={upscaler or 'from settings'}"
        + (f"; max_upscale={max_upscale.group(1)}" if max_upscale else ""),
    )

    scale = None
    mode = fixed.get("upscaler_mode", "")
    try:
        scale = float(mode)
    except ValueError:
        if mode.lower() == "quality":
            scale = QUALITY_SCALE
    ratio = next((float(m.group(1)) for line in lines if (m := re.search(r"render/display (\d+\.\d+)\)", line))), None)
    scale_ok = any(v is not None and abs(v - QUALITY_SCALE) < 0.003 for v in (scale, ratio)) and not any(
        v is not None and abs(v - QUALITY_SCALE) >= 0.003 for v in (scale, ratio)
    )
    render_ok = max_render is None or max_render.group(1) == PORTWATCH_RENDER
    _check(
        checks,
        "fsr_quality_2560x1440",
        scale_ok and render_ok,
        f"upscaler_mode={mode or 'not fixed'}, render/display={ratio if ratio is not None else 'not logged'}"
        + (f", max_render={max_render.group(1)}" if max_render else ""),
    )

    rt_on = any("host ray tracing: on" in line for line in lines)
    rt_off = [line for line in lines if re.search(r"host ray tracing: (off,|LARP_RT=off|needs tier|a pass of ours does not compile)", line)]
    _check(checks, "ray_tracing_on", rt_on and not rt_off, "host ray tracing on" if rt_on and not rt_off else
           ("host ray tracing not on" + (f": {short_line(rt_off[0])}" if rt_off else "")))

    fg_fixed = fixed.get("frame_generation", "")
    fg_lines = [line for line in lines if FG_ACTIVE_RE.search(line)]
    fg_off_start = any("frame generation off at the start" in line for line in lines)
    _check(
        checks,
        "frame_generation_off",
        not fg_lines and (fg_fixed == "off" or (not fg_fixed and fg_off_start)),
        f"frame_generation={fg_fixed or ('off at the start' if fg_off_start else 'unknown')}"
        + (f"; active: {short_line(fg_lines[0], 120)}" if fg_lines else ""),
    )

    crit = critical_lines(lines)
    _check(checks, "no_critical_errors", not crit, f"{len(crit)} critical line(s)" + (f": {short_line(crit[0])}" if crit else ""))

    failures = [f"{c['name']}: {c['detail']}" for c in checks if not c["ok"]]
    return {"preset": preset, "applicable": True, "ok": not failures, "checks": checks, "failures": failures}


# ---------------------------------------------------------------------------
# Samplers (1 Hz, inside auto-bench's poll loop)
# ---------------------------------------------------------------------------


def _read_int(path: Path) -> int | None:
    try:
        return int(path.read_text().strip())
    except (OSError, ValueError):
        return None


def find_amdgpu_card() -> Path | None:
    """The DRM device with the most VRAM (the discrete card)."""
    best, best_total = None, 0
    for total_path in sorted(Path("/sys/class/drm").glob("card[0-9]*/device/mem_info_vram_total")):
        total = _read_int(total_path) or 0
        if total > best_total:
            best, best_total = total_path.parent, total
    return best


class GpuSampler:
    """Device-wide memory, load and hwmon telemetry for one amdgpu card."""

    def __init__(self, device: Path | None = None):
        self.device = device or find_amdgpu_card()
        self.hwmon = None
        if self.device is not None:
            self.hwmon = next(iter(sorted((self.device / "hwmon").glob("hwmon*"))), None)
        # AMD hwmon slots differ across cards. Read optional sensors by
        # label once, keeping the legacy edge/sclk fallback for old drivers.
        self.sensors = {}
        if self.hwmon is not None:
            labels = {"junction": ("junction_c", 1e3), "mem": ("mem_temp_c", 1e3),
                      "mclk": ("mclk_mhz", 1e6)}
            for pattern in ("temp*_label", "freq*_label"):
                for path in self.hwmon.glob(pattern):
                    try:
                        label = path.read_text().strip().lower()
                    except OSError:
                        continue
                    if label in labels:
                        key, scale = labels[label]
                        self.sensors[key] = (path.with_name(path.name.removesuffix("_label") + "_input"), scale)
        self.vram_total_mb = (_read_int(self.device / "mem_info_vram_total") or 0) // (1 << 20) if self.device else 0
        self.gtt_total_mb = (_read_int(self.device / "mem_info_gtt_total") or 0) // (1 << 20) if self.device else 0

    def sample(self) -> dict:
        if self.device is None:
            return {}
        s: dict = {}
        vram = _read_int(self.device / "mem_info_vram_used")
        gtt = _read_int(self.device / "mem_info_gtt_used")
        if vram is not None:
            s["vram_mb"] = round(vram / (1 << 20), 1)
        if gtt is not None:
            s["gtt_mb"] = round(gtt / (1 << 20), 1)
        busy = _read_int(self.device / "gpu_busy_percent")
        if busy is not None:
            s["busy_pct"] = busy
        mem_busy = _read_int(self.device / "mem_busy_percent")
        if mem_busy is not None and 0 <= mem_busy <= 100:
            s["mem_busy_pct"] = mem_busy
        if self.hwmon is not None:
            for key, (path, scale) in self.sensors.items():
                value = _read_int(path)
                if value is not None:
                    s[key] = round(value / scale, 1)
            power = _read_int(self.hwmon / "power1_average")
            if power is None:
                power = _read_int(self.hwmon / "power1_input")
            if power is not None and power >= 0:
                s["power_w"] = round(power / 1e6, 1)
            temp = _read_int(self.hwmon / "temp1_input")
            if temp is not None:
                s["temp_c"] = round(temp / 1000.0, 1)
            sclk = _read_int(self.hwmon / "freq1_input")
            if sclk is not None:
                s["sclk_mhz"] = round(sclk / 1e6)
        return s


def _session_of(pid: str) -> int | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    # Fields after the parenthesised comm: state ppid pgrp session ...
    rest = stat.rsplit(")", 1)[-1].split()
    try:
        return int(rest[3])
    except (IndexError, ValueError):
        return None


class ProcessRamSampler:
    """Resident memory of the game process (its Wine process carries the exe
    name as comm). Restricted to one session when given."""

    def __init__(self, exe_name: str = DEFAULT_EXE_NAME, session: int | None = None):
        self.comm = (exe_name or DEFAULT_EXE_NAME)[:15].lower()
        self.exe = (exe_name or DEFAULT_EXE_NAME).lower()
        self.session = session
        self.pid: str | None = None

    def _find(self) -> str | None:
        uid = os.getuid()
        fallback = None
        for d in Path("/proc").iterdir():
            if not d.name.isdigit():
                continue
            try:
                if d.stat().st_uid != uid:
                    continue
                comm = (d / "comm").read_text().strip().lower()
            except OSError:
                continue
            if comm != self.comm:
                try:
                    cmd = (d / "cmdline").read_bytes().split(b"\0", 1)[0].decode("utf-8", "replace").lower()
                except OSError:
                    continue
                if not cmd.replace("\\", "/").endswith("/" + self.exe):
                    continue
            if self.session is None or _session_of(d.name) == self.session:
                return d.name
            fallback = fallback or d.name
        return fallback

    def sample(self) -> dict:
        if self.pid is None or not Path(f"/proc/{self.pid}").exists():
            self.pid = self._find()
        if self.pid is None:
            return {}
        try:
            for line in Path(f"/proc/{self.pid}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    return {"rss_mb": round(int(line.split()[1]) / 1024.0, 1)}
        except (OSError, ValueError, IndexError):
            self.pid = None
        return {}


def summarize_samples(samples: list[dict], t0: float | None = None, t1: float | None = None) -> dict:
    """Start/end/peak/median/slope of the 1 Hz samples whose `t` lies in
    [t0, t1] (seconds). Memory in MB, slope in MB per minute."""
    win = [s for s in samples if (t0 is None or s["t"] >= t0) and (t1 is None or s["t"] <= t1)]
    out: dict = {"samples": len(win)}
    if not win:
        return out
    for key in ("vram_mb", "gtt_mb", "rss_mb"):
        pts = [(s["t"], s[key]) for s in win if key in s]
        if not pts:
            continue
        name = key[:-3]
        vals = [v for _, v in pts]
        out[f"{name}_start_mb"] = vals[0]
        out[f"{name}_end_mb"] = vals[-1]
        out[f"{name}_peak_mb"] = max(vals)
        out[f"{name}_median_mb"] = round(statistics.median(vals), 1)
        slope = slope_per_min(pts)
        out[f"{name}_slope_mb_min"] = round(slope, 2) if slope is not None else None
    temps = [s["temp_c"] for s in win if "temp_c" in s]
    if temps:
        out["gpu_temp_max_c"] = max(temps)
        out["gpu_temp_mean_c"] = round(statistics.fmean(temps), 1)
    clocks = [s["sclk_mhz"] for s in win if "sclk_mhz" in s]
    if clocks:
        out["sclk_mean_mhz"] = round(statistics.fmean(clocks))
    busy = [s["busy_pct"] for s in win if "busy_pct" in s]
    if busy:
        out["gpu_busy_mean_pct"] = round(statistics.fmean(busy), 1)
    for key, metric, aggregate in [
        ("junction_c", "junction_max_c", max),
        ("mem_temp_c", "mem_temp_max_c", max),
        ("mem_busy_pct", "mem_busy_mean_pct", statistics.fmean),
        ("power_w", "power_mean_w", statistics.fmean),
        ("mclk_mhz", "mclk_mean_mhz", statistics.fmean),
    ]:
        values = [s[key] for s in win if key in s]
        if values:
            out[metric] = round(aggregate(values), 1)
    return out


def memory_for_report(sysfs: dict, mango: dict) -> dict:
    """The memory part of a Lab report (VRAM used, game-process RAM used),
    in GB as testers type them, with where each number came from."""
    out: dict = {}
    if "vram_peak_mb" in sysfs:
        out["vram_peak_gib"] = round(sysfs["vram_peak_mb"] / 1024.0, 2)
        out["vram_median_gib"] = round(sysfs["vram_median_mb"] / 1024.0, 2)
        out["vram_source"] = "sysfs mem_info_vram_used (GPU-wide, 1 Hz)"
    elif "vram_peak_gib" in mango:
        out["vram_peak_gib"] = round(mango["vram_peak_gib"], 2)
        out["vram_median_gib"] = round(mango["vram_median_gib"], 2)
        out["vram_source"] = "MangoHud gpu_vram_used (GPU-wide)"
    if "gtt_peak_mb" in sysfs:
        out["gtt_peak_gib"] = round(sysfs["gtt_peak_mb"] / 1024.0, 2)
    if "vram_slope_mb_min" in sysfs:
        out["vram_slope_mb_min"] = sysfs["vram_slope_mb_min"]
    if "process_ram_peak_gib" in mango:
        out["ram_process_peak_gib"] = round(mango["process_ram_peak_gib"], 2)
        out["ram_process_median_gib"] = round(mango["process_ram_median_gib"], 2)
        out["ram_source"] = "MangoHud procmem (process_rss)"
    elif "rss_peak_mb" in sysfs:
        out["ram_process_peak_gib"] = round(sysfs["rss_peak_mb"] / 1024.0, 2)
        out["ram_process_median_gib"] = round(sysfs["rss_median_mb"] / 1024.0, 2)
        out["ram_source"] = "/proc VmRSS of the game process (1 Hz)"
    return out


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def _cmd_export(a: argparse.Namespace) -> int:
    log = read_mangohud(Path(a.csv))
    if log is None:
        print(f"error: {a.csv}: no MangoHud frametime/elapsed header", file=sys.stderr)
        return 2
    frames = frames_between(log, a.start_offset)
    verdict = export_presentmon(frames, Path(a.output), a.exe_name)
    print(json.dumps(verdict, indent=2))
    return 0 if verdict["ok"] else 3


def _cmd_check(a: argparse.Namespace) -> int:
    path = Path(a.log)
    verdict = check_frame_log(path.read_text(encoding="utf-8", errors="replace"), a.exe_name or None, path.name)
    print(json.dumps(verdict, indent=2))
    return 0 if verdict["ok"] else 3


def _cmd_stats(a: argparse.Namespace) -> int:
    log = read_mangohud(Path(a.csv))
    if log is None:
        print(f"error: {a.csv}: no MangoHud frametime/elapsed header", file=sys.stderr)
        return 2
    frames = frames_between(log, a.start_offset)
    out = frame_stats([f.ms for f in frames])
    out["span_secs"] = round(span_secs(frames), 3)
    out["memory"] = mango_memory(frames)
    print(json.dumps(out, indent=2))
    return 0


def _cmd_conform(a: argparse.Namespace) -> int:
    text = Path(a.log).read_text(encoding="utf-8", errors="replace")
    result = portwatch_conformance(text, a.preset)
    if a.json:
        print(json.dumps(result, indent=2))
    else:
        for c in result["checks"]:
            print(f"    {'ok  ' if c['ok'] else 'FAIL'} {c['name']}: {c['detail']}")
        print(f"    PortWatch {a.preset}: {'conforms' if result['ok'] else 'does NOT conform'}")
    return 0 if result["ok"] else 3


def second_fps(times: list[float]) -> list[float]:
    """Frame rate of each whole second of frames (what an overlay's lowest
    and highest show)."""
    out: list[float] = []
    n, acc = 0, 0.0
    for t in times:
        n += 1
        acc += t
        if acc >= 1000.0:
            out.append(1000.0 * n / acc)
            n, acc = 0, 0.0
    return out


def _preamble_ram_gib(preamble: bytes) -> float | None:
    """Total RAM from MangoHud's system-info lines (the `ram` column, kB)."""
    lines = preamble.decode("utf-8", "replace").splitlines()
    for head, row in zip(lines, lines[1:]):
        cols = head.split(",")
        if "ram" in cols and "os" in cols:
            try:
                return int(row.split(",")[cols.index("ram")]) / (1 << 20)
            except (ValueError, IndexError):
                return None
    return None


def _png_size(path: Path) -> tuple[int, int] | None:
    try:
        head = path.read_bytes()[:24]
    except OSError:
        return None
    if head[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    return int.from_bytes(head[16:20], "big"), int.from_bytes(head[20:24], "big")


def _cmd_form(a: argparse.Namespace) -> int:
    """Every number the Lab's report form (https://portwatch-vi.xyz/lab/#report)
    asks for, in its order, from one play session."""
    log = read_mangohud(Path(a.csv))
    if log is None:
        print(f"error: {a.csv}: no MangoHud frametime/elapsed header", file=sys.stderr)
        return 2
    frames = log.frames
    if a.skip_secs > 0:
        frames = [f for f in frames if f.ns >= a.skip_secs * 1e9]
    times = [f.ms for f in frames]
    game_log = Path(a.log) if a.log else None
    text = game_log.read_text(encoding="utf-8", errors="replace") if game_log and game_log.is_file() else ""
    lines = clean_lines(text) if text else []
    conf = portwatch_conformance(text) if text else None
    checks = {c["name"]: c for c in (conf or {}).get("checks", [])}

    def line(label: str, value: str) -> None:
        print(f"  {label:<22} {value}")

    def mark(name: str) -> str:
        c = checks.get(name)
        return "?" if c is None else ("ok" if c["ok"] else "NO")

    print("1. What you tested")
    build = next((m.group(1) for l in lines if (m := re.search(r'VODKA-BUILD-ID:([^;"]+)', l))), "")
    version = os.environ.get("RADEONVI_VERSION", "")
    line("Build", "RadeonVI")
    line("Version", version or build or "(not known: run from the package or give the commit)")

    print("2. Your settings")
    if conf:
        line("1440p -> 4K", f"{mark('output_3840x2160')} output, {mark('fsr_quality_2560x1440')} 2560x1440 render ({checks['fsr_quality_2560x1440']['detail']})")
        line("Upscaler", "FSR, on Quality" if checks["fsr_upscaler"]["ok"] and checks["fsr_quality_2560x1440"]["ok"] else f"NOT FSR Quality: {checks['fsr_upscaler']['detail']}")
        line("Ray tracing", "On" if checks["ray_tracing_on"]["ok"] else f"Off ({checks['ray_tracing_on']['detail']})")
        line("No frame generation", f"{mark('frame_generation_off')} ({checks['frame_generation_off']['detail']})")
        line("Settings rule", "followed" if conf["ok"] else "NOT followed: " + "; ".join(conf["failures"]))
    else:
        line("Settings", f"no game log ({a.log}): pass --log to check them")

    print("3. How far it got")
    line("How far", "pick by hand (Playable = you controlled a character)")
    span = span_secs(frames)
    line("Time played", f"{span / 60.0:.1f} min logged" + ("" if span >= FULL_WEIGHT_SECS else " (under 5 min counts half)"))
    crit = critical_lines(lines) if lines else []
    line("Crashes", "0" if lines and not crit else (f"check: {len(crit)} critical line(s), first: {short_line(crit[0], 100)}" if crit else "? (no game log)"))

    print("4. Frame rate")
    lab = lab_frame_stats(times)
    secs = second_fps(times)
    if lab:
        line("Average", f"{lab['avg']} fps")
        line("Lowest", f"{min(secs):.1f} fps (slowest second; the Lab's 1% low is {lab['low1']} fps)" if secs else "?")
        line("Highest", f"{max(secs):.1f} fps (fastest second)" if secs else "?")
    out = Path(a.frames_out) if a.frames_out else Path(a.csv).with_name("portwatch-frames.csv")
    verdict = export_presentmon(frames, out, a.exe_name)
    if verdict["ok"]:
        line("Frame-time log", f"{out} (passes the Lab's check; upload it)")
        for w in verdict["warnings"]:
            line("", f"note: {w}")
    else:
        line("Frame-time log", f"not written: {verdict['why']}")

    print("5. Memory")
    mem = mango_memory(frames)
    vram_total = None
    card = find_amdgpu_card()
    if card is not None:
        total = _read_int(card / "mem_info_vram_total")
        vram_total = total / (1 << 30) if total else None
    if "vram_peak_gib" in mem:
        line("Video memory used", f"{mem['vram_peak_gib']:.1f} GB peak, GPU-wide (median {mem['vram_median_gib']:.1f})")
    else:
        line("Video memory used", "? (no gpu_vram_used column: MangoHud's vram option)")
    if "process_ram_peak_gib" in mem:
        line("RAM used by the game", f"{mem['process_ram_peak_gib']:.1f} GB peak (median {mem['process_ram_median_gib']:.1f})")
    else:
        line("RAM used by the game", "? (no process_rss column: MangoHud's procmem option)")
    if vram_total and "vram_peak_gib" in mem:
        full = mem["vram_peak_gib"] >= 0.97 * vram_total
        line("Ran out of video mem", f"{'likely: ' if full else 'no: '}{mem['vram_peak_gib']:.2f} of {vram_total:.2f} GB at the peak")
    ram_total = _preamble_ram_gib(log.preamble)
    if ram_total and "system_ram_peak_gib" in mem:
        full = mem["system_ram_peak_gib"] >= 0.95 * ram_total
        line("RAM was full", f"{'likely: ' if full else 'no: '}{mem['system_ram_peak_gib']:.1f} of {ram_total:.1f} GB used at the peak")

    print("6. Graphical fidelity")
    line("Fidelity", "by eye, against the Series X")

    print("7. Evidence")
    shots: list[Path] = []
    for d in ([Path(a.captures)] if a.captures else []) + [Path("/tmp")]:
        pattern = "*.png" if a.captures and d == Path(a.captures) else "gamescope_*.png"
        shots += sorted(d.glob(pattern), key=lambda q: q.stat().st_mtime)[-5:]
    if shots:
        for shot in shots:
            size = _png_size(shot)
            ok = size == (3840, 2160)
            line("Screenshot", f"{shot} ({'x'.join(map(str, size)) if size else '?'}{'' if ok else ', NOT 3840x2160'})")
    else:
        line("Screenshot", "none found: gamescope's Super+S saves /tmp/gamescope_*.png at 3840x2160; post it in #evidence")
    return 0


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    exe_default = os.environ.get("PORTWATCH_EXE_NAME") or DEFAULT_EXE_NAME
    e = sub.add_parser("export", help="MangoHud CSV -> PortWatch (PresentMon-style) frame log")
    e.add_argument("csv")
    e.add_argument("-o", "--output", required=True)
    e.add_argument("--exe-name", default=exe_default)
    e.add_argument("--start-offset", type=int, default=0, help="byte offset of the first in-world row")
    e.set_defaults(func=_cmd_export)
    c = sub.add_parser("check", help="check a frame-time log as the PortWatch Lab does")
    c.add_argument("log")
    c.add_argument("--exe-name", default=exe_default, help="the build's exe_name ('' to skip)")
    c.set_defaults(func=_cmd_check)
    s = sub.add_parser("stats", help="frame and memory statistics of a MangoHud CSV")
    s.add_argument("csv")
    s.add_argument("--start-offset", type=int, default=0)
    s.set_defaults(func=_cmd_stats)
    f = sub.add_parser("conform", help="PortWatch settings conformance of a game log")
    f.add_argument("log")
    f.add_argument("--preset", default=PORTWATCH_PRESET)
    f.add_argument("--json", action="store_true")
    f.set_defaults(func=_cmd_conform)
    r = sub.add_parser("form", help="the Lab report form's numbers from one play session")
    r.add_argument("csv", help="MangoHud per-frame CSV of the session")
    r.add_argument("--log", default="/tmp/vodka_amd_play.log", help="the game log (run-linux.sh --log)")
    r.add_argument("--skip-secs", type=float, default=0.0, help="drop the first N seconds (loading, menus)")
    r.add_argument("--frames-out", help="where to write the Lab frame-time log (default: portwatch-frames.csv beside the CSV)")
    r.add_argument("--captures", help="a folder of engine captures (LARP_CAPTURE) to list")
    r.add_argument("--exe-name", default=exe_default)
    r.set_defaults(func=_cmd_form)
    a = p.parse_args(argv)
    return a.func(a)


if __name__ == "__main__":
    raise SystemExit(main())
