#!/usr/bin/env python3
"""
Native Linux GTK4 + Libadwaita desktop launcher for VODKA Linux + AMD (RDNA 2/3).
Includes Play, Log, Graphics, PortWatch Lab (Lab Runs, PortWatch
evidence sessions, Sanitized Zip with the Lab's frame-time log, Markdown Export,
Endpoint Upload), and Setup tabs.

The PortWatch Lab is https://portwatch-vi.xyz/lab/ (reports are filed by hand
at /lab/#report). playability.minixs.dev is a separate MiniXS-only site.
"""

from __future__ import annotations

import copy
import getpass
import json
import os
import re
import shlex
import shutil
import threading
import signal
import socket
import subprocess
import sys
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402


REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT / "scripts"))
import portwatch_log  # noqa: E402
USER_ENV_PATH = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "vodka-linux-amd/linux.env"
# A read-only install (a Nix store path, a system package) keeps settings in
# the user's config folder, which run-linux.sh also reads, and has no
# source tree to build or desktop entry to write.
READ_ONLY_INSTALL = not os.access(REPO_ROOT, os.W_OK)
LINUX_ENV_PATH = USER_ENV_PATH if READ_ONLY_INSTALL else REPO_ROOT / "linux.env"
RESOLUTIONS = (REPO_ROOT / "scripts/lib/resolutions.txt").read_text().split()
DEFAULT_DATA_DIR = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local/share") / "vodka-linux-amd/data"
DEFAULT_CACHE_DIR = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "vodka-linux-amd"
DEFAULT_LOG_PATH = Path("/tmp/vodka_amd_play.log")
# The PortWatch Lab, where testers nominate builds and file reports. Not
# playability.minixs.dev: that site only takes official signed MiniXS releases.
PORTWATCH_PORTAL_URL = "https://portwatch-vi.xyz/lab/"
PORTWATCH_REPORT_URL = "https://portwatch-vi.xyz/lab/#report"
PORTWATCH_VI_URL = "https://github.com/4lwayz/portwatch-vi"
FORK_REPO_URL = "https://github.com/Andbal23/RadeonVI"

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")
_QUOTED_PRIVATE_PATH_RE = re.compile(
    r'''(["'])(?:/(?:home|run/media|media|mnt)/|[A-Za-z]:[\\/])[^\r\n]*?\1''',
    re.IGNORECASE,
)
_HOME_UNIX_RE = re.compile(r"/home/[^\s\"'<>|;,\]]+")
_HOME_WIN_RE = re.compile(
    r"(?:[A-Za-z]:\\{1,2}home\\{1,2}[A-Za-z0-9._-]+|C:\\{1,2}users\\{1,2}[A-Za-z0-9._-]+)",
    re.IGNORECASE,
)
_MOUNT_UNIX_RE = re.compile(r"/(?:run/media|media|mnt)/[^\s\"'<>|;,\]]+")
_MOUNT_WIN_RE = re.compile(
    r"[A-Za-z]:\\{1,2}(?:run\\{1,2}media|media|mnt)\\{1,2}[^\s\"'<>|;,\]]+",
    re.IGNORECASE,
)
_WINE_DRIVE_RE = re.compile(r"(?<![A-Za-z0-9_])[A-Za-z]:\\{1,2}[^\s\"'<>|;,\]]+")
_TMP_SESSION_RE = re.compile(r"/tmp/claude-[^\s\"'<>|;,\]]+")
_EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Match valid IPv4 addresses (first octet >= 10, each octet 0-255) so 4-part
# version strings like 1.0.2.1 or 3.1.6.0 are preserved intact.
_IPV4_RE = re.compile(
    r"(?<![A-Za-z0-9_.\-/])"
    r"(?:(?:1\d\d|2[0-4]\d|25[0-5]|[1-9]\d)\.)"
    r"(?:(?:1\d\d|2[0-4]\d|25[0-5]|[1-9]?\d)\.){2}"
    r"(?:1\d\d|2[0-4]\d|25[0-5]|[1-9]?\d)"
    r"(?![A-Za-z0-9_.])"
)
_VERSION_PREFIX_RE = re.compile(r"(?:mesa|radv|vkd3d|version|ver|build|driver|api|v)\s*[:=]?\s*$", re.IGNORECASE)


def _runtime_identity_patterns() -> tuple[re.Pattern[str] | None, re.Pattern[str] | None]:
    user_rx = None
    try:
        user = os.environ.get("USER") or getpass.getuser()
        if user and len(user) >= 3 and user.lower() not in ("root", "user", "admin", "linux"):
            user_rx = re.compile(rf"\b{re.escape(user)}\b", re.IGNORECASE)
    except Exception:
        pass
    host_rx = None
    try:
        host = socket.gethostname().split(".", 1)[0]
        if host and len(host) >= 3 and host.lower() not in ("localhost", "archlinux", "linux"):
            host_rx = re.compile(rf"\b{re.escape(host)}\b", re.IGNORECASE)
    except Exception:
        pass
    return user_rx, host_rx


def scrub_log_text(text: str, strip_ansi: bool = True) -> str:
    if strip_ansi:
        text = _ANSI_RE.sub("", text)
    text = _QUOTED_PRIVATE_PATH_RE.sub(lambda m: f"{m[1]}[PATH]{m[1]}", text)
    text = _HOME_UNIX_RE.sub("[PATH]", text)
    text = _HOME_WIN_RE.sub(lambda _m: r"C:\users\[USER]", text)
    text = _MOUNT_UNIX_RE.sub("/mnt/[MOUNT]", text)
    text = _MOUNT_WIN_RE.sub(lambda _m: r"Z:\[MOUNT]", text)
    text = _WINE_DRIVE_RE.sub(lambda _m: r"[DRIVE]\[PATH]", text)
    text = _TMP_SESSION_RE.sub("/tmp/[SESSION]", text)
    text = _EMAIL_RE.sub("[EMAIL]", text)

    def _replace_ip(match: re.Match[str]) -> str:
        val = match.group(0)
        if val == "127.0.0.1":
            return val
        prefix = text[max(0, match.start() - 16) : match.start()]
        if _VERSION_PREFIX_RE.search(prefix):
            return val
        return "[IP]"

    text = _IPV4_RE.sub(_replace_ip, text)
    user_rx, host_rx = _runtime_identity_patterns()
    if host_rx is not None:
        text = host_rx.sub("[HOST]", text)
    if user_rx is not None:
        text = user_rx.sub("[USER]", text)
    return text


def _scrub_obj(obj):
    if isinstance(obj, str):
        return scrub_log_text(obj)
    if isinstance(obj, list):
        return [_scrub_obj(v) for v in obj]
    if isinstance(obj, dict):
        return {k: _scrub_obj(v) for k, v in obj.items()}
    return obj


def _sanitize_run_record(
    run: dict,
    has_log: bool = False,
    shot_names: list[str] | None = None,
    has_frames: bool = False,
    has_portwatch_log: bool = False,
) -> dict:
    clean = _scrub_obj(copy.deepcopy(run))
    clean["log_path"] = "play.log" if has_log else ""
    attachments = clean.setdefault("attachments", {})
    if shot_names is not None:
        attachments["screenshots"] = [f"screenshots/{name}" for name in shot_names]
        attachments["has_4k_evidence"] = len(shot_names) > 0
    elif isinstance(attachments.get("screenshots"), list):
        attachments["screenshots"] = [f"screenshots/{Path(s).name}" for s in attachments["screenshots"]]
    if frames := attachments.get("mangohud"):
        frames["path"] = "mangohud-frames.csv" if has_frames else ""
    if attachments.get("portwatch_frames") or has_portwatch_log:
        attachments["portwatch_frames"] = "portwatch-frames.csv" if has_portwatch_log else ""
    clean.setdefault("repo_url", FORK_REPO_URL)
    return clean


def format_markdown_report(run: dict) -> str:
    hw = run.get("hardware", {})
    cfg = run.get("settings_summary", {})
    perf = run.get("performance", {})
    stab = run.get("stability", {})
    static = perf.get("static", {})
    spin = perf.get("spin", {})
    repo_url = run.get("repo_url", FORK_REPO_URL)
    commit = run.get("git_commit", "")
    repo_str = f"[{repo_url}]({repo_url})" + (f" (`{commit}`)" if commit else "")
    stack_parts = [p for p in (hw.get("driver"), hw.get("kernel") and f"Kernel {hw['kernel']}", hw.get("proton"), hw.get("vkd3d") and f"vkd3d {hw['vkd3d']}", hw.get("display_session")) if p]
    stack_line = f"- **Linux Stack:** {' | '.join(stack_parts)}\n" if stack_parts else ""
    mango = run.get("attachments", {}).get("mangohud", {})
    mango_line = f"- **MangoHud:** {mango['frames']} frames over {mango['duration_secs']} s in-world\n" if mango else ""
    mem = run.get("memory") or {}
    mem_parts = []
    if mem.get("vram_peak_gib") is not None:
        mem_parts.append(f"VRAM peak {mem['vram_peak_gib']} GB (median {mem.get('vram_median_gib', '?')} GB)")
    if mem.get("gtt_peak_gib") is not None:
        mem_parts.append(f"GTT peak {mem['gtt_peak_gib']} GB")
    if mem.get("ram_process_peak_gib") is not None:
        mem_parts.append(f"game-process RAM peak {mem['ram_process_peak_gib']} GB (median {mem.get('ram_process_median_gib', '?')} GB)")
    mem_line = f"- **Memory:** {' | '.join(mem_parts)}\n" if mem_parts else ""
    stab_f = perf.get("frame_stability") or {}
    stab_line = (
        f"- **Frame Stability:** frame-to-frame p95 {stab_f.get('delta_p95_ms')} ms, largest {stab_f.get('delta_max_ms')} ms | "
        f"spikes >50 ms: {stab_f.get('spikes_50')}, >100 ms: {stab_f.get('spikes_100')}\n"
        if stab_f.get("delta_p95_ms") is not None
        else ""
    )
    pwr = run.get("portwatch") or {}
    conf = pwr.get("conformance") or {}
    flog = pwr.get("frame_log") or {}
    pw_line = ""
    if pwr:
        rule = "follows the Lab's settings rule" if conf.get("ok") else ("does NOT follow the settings rule" if conf else "not checked")
        log_note = (
            f"frame log `portwatch-frames.csv` (Application `{flog.get('exe_name', pwr.get('exe_name', '?'))}`) passes the Lab's log check"
            if flog.get("ok")
            else "no Lab frame log"
        )
        mins = (pwr.get("in_world_secs") or 0) / 60.0
        weight = "full weight" if pwr.get("full_weight") else "under 5 min: counts half"
        pw_line = f"- **PortWatch:** {rule} | {log_note} | {mins:.1f} min in the world ({weight})\n"
    return (
        f"### VODKA Linux + AMD — PortWatch Lab Report (`{run.get('id', 'unknown')}`)\n"
        f"- **Preset:** `{run.get('preset', 'custom')}` | **Layer:** `{run.get('layer_version', 'vodka-linux-amd')}` | **Repo:** {repo_str}\n"
        f"- **Hardware:** {hw.get('gpu', 'AMD GPU')} ({hw.get('vram_gb', '?')} GB VRAM) | {hw.get('cpu', 'CPU')} | {hw.get('ram_gb', '?')} GB RAM | {hw.get('os', 'Linux')}\n"
        f"{stack_line}"
        f"- **Settings:** {cfg.get('resolution', '?')} | {cfg.get('display', '?')} | {cfg.get('upscaler', '?')} | FG: {cfg.get('frame_gen', 'Off')} | RT: {cfg.get('ray_tracing', 'HW-RT')}\n"
        f"- **Overall Performance:** **{perf.get('avg_fps', '?')} avg FPS** | **1% Low: {perf.get('p1_low_fps', '?')} FPS** | **0.1% Low: {perf.get('p01_low_fps', '?')} FPS** | Avg Frame: {perf.get('avg_frametime_ms', '?')} ms\n"
        f"{mango_line}"
        f"{stab_line}"
        f"{mem_line}"
        f"{pw_line}"
        f"- **Static Baseline:** {static.get('avg_fps', '?')} avg FPS (1% Low: {static.get('p1_low_fps', '?')}, 0.1% Low: {static.get('p01_low_fps', '?')}, Med Present: {static.get('median_present_ms', '?')} ms)\n"
        f"- **360° Camera Spin:** {spin.get('avg_fps', '?')} avg FPS (1% Low: {spin.get('p1_low_fps', '?')}, 0.1% Low: {spin.get('p01_low_fps', '?')}, P99 Present: {spin.get('p99_present_ms', '?')} ms)\n"
        f"- **Stability:** Exit `{stab.get('exit_code', 0)}` | Critical Errors: `{stab.get('critical_errors', 0)}` | Untranslated Shaders: `{stab.get('untranslated_shaders', 0)}` | Quad-Mask Missing: `{stab.get('quad_mask_missing', 0)}`\n"
    )


def portwatch_evidence_log(run: dict) -> str:
    """The run's PortWatch frame-time log, only if the run followed the Lab's
    settings rule and the log still passes the Lab's own check (header with
    MsBetweenPresents, >= 300 frames and 60 s, the build's process name, no
    generated frames). Evidence that fails is never exported."""
    pwr = run.get("portwatch") or {}
    path = (run.get("attachments") or {}).get("portwatch_frames") or ""
    if not path or not (pwr.get("conformance") or {}).get("ok") or not Path(path).is_file():
        return ""
    text = Path(path).read_text(encoding="utf-8", errors="replace")
    exe = pwr.get("exe_name") or portwatch_log.DEFAULT_EXE_NAME
    return text if portwatch_log.check_frame_log(text, exe, Path(path).name)["ok"] else ""


def export_sanitized_zip(run: dict, exports_dir: Path) -> Path:
    exports_dir.mkdir(parents=True, exist_ok=True)
    run_id = run.get("id", f"lab-{int(datetime.now().timestamp())}")
    zip_path = exports_dir / f"vodka-{run_id}.zip"
    log_raw = run.get("log_path", "")
    log_path = Path(log_raw) if log_raw else None
    scrubbed_log = (
        scrub_log_text(log_path.read_text(encoding="utf-8", errors="replace"), strip_ansi=True)
        if (log_path and log_path.is_file())
        else ""
    )
    valid_shots: list[Path] = []
    for shot in run.get("attachments", {}).get("screenshots", []):
        sp = Path(shot)
        if sp.is_file():
            valid_shots.append(sp)
    frame_path = run.get("attachments", {}).get("mangohud", {}).get("path")
    frames = Path(frame_path).read_text(encoding="utf-8", errors="replace") if frame_path and Path(frame_path).is_file() else ""
    portwatch_frames = portwatch_evidence_log(run)
    clean_run = _sanitize_run_record(
        run,
        has_log=bool(scrubbed_log),
        shot_names=[sp.name for sp in valid_shots],
        has_frames=bool(frames),
        has_portwatch_log=bool(portwatch_frames),
    )
    with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("lab_run.json", json.dumps(clean_run, indent=2))
        zf.writestr("report.md", format_markdown_report(clean_run))
        if scrubbed_log:
            zf.writestr("play.log", scrubbed_log)
        if frames:
            zf.writestr("mangohud-frames.csv", scrub_log_text(frames))
        if portwatch_frames:
            # Upload this file as the frame-time log at /lab/#report.
            zf.writestr("portwatch-frames.csv", portwatch_frames)
        for sp in valid_shots:
            zf.write(sp, arcname=f"screenshots/{sp.name}")
    return zip_path


def parse_env_file(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].strip()
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip()
        try:
            parts = shlex.split(v, comments=True)
        except ValueError:
            continue
        values[k] = parts[0] if parts else ""
    return values


def effective_env() -> dict[str, str]:
    return parse_env_file(USER_ENV_PATH) | parse_env_file(LINUX_ENV_PATH)


def save_env_file(path: Path, updates: dict[str, str]) -> None:
    existing_lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else [
        "# Local Linux+AMD environment for vodka-linux-amd (untracked in git)"
    ]
    seen: set[str] = set()
    out: list[str] = []
    for raw in existing_lines:
        stripped = raw.strip()
        key = None
        if stripped and not stripped.startswith("#") and "=" in stripped:
            cand = stripped[7:].strip() if stripped.startswith("export ") else stripped
            key = cand.split("=", 1)[0].strip()
        if key and key in updates:
            prefix = "export " if stripped.startswith("export ") else ""
            out.append(f"{prefix}{key}={shlex.quote(updates[key])}")
            seen.add(key)
        else:
            out.append(raw)
    for k, v in updates.items():
        if k not in seen:
            out.append(f"{k}={shlex.quote(v)}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def parse_settings_ini(path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    if not path.exists():
        return data
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or line.startswith(";") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        data[k.strip()] = v.strip()
    return data


def save_settings_ini(path: Path, updates: dict[str, str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines() if path.exists() else []
    seen: set[str] = set()
    out: list[str] = []
    for raw in lines:
        stripped = raw.strip()
        if stripped and not stripped.startswith("#") and not stripped.startswith(";") and "=" in stripped:
            k = stripped.split("=", 1)[0].strip()
            if k in updates:
                out.append(f"{k} = {updates[k]}")
                seen.add(k)
                continue
        out.append(raw)
    for k, v in updates.items():
        if k not in seen:
            out.append(f"{k} = {v}")
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


FSR_SCALES = {"native": 1.0, "ultra quality": 0.77, "quality": 2 / 3,
              "balanced": 0.58, "performance": 0.5, "ultra performance": 1 / 3}


def fsr_render_size(output: str, mode: str) -> str:
    # Matches scaled_size in crates/larp-gpu/src/dlss.rs for the FSR backend.
    scale = FSR_SCALES[mode]
    sides = (min(int(n * scale / 16 + 0.5), n // 16) * 16 for n in map(int, output.split("x")))
    return " × ".join(map(str, sides))


def display_label(size: str) -> str:
    w, h = map(int, size.split("x"))
    aspect = "32:9" if w * 9 == h * 32 else "Ultrawide" if w * 9 > h * 16 else "16:10" if w * 10 == h * 16 else "16:9"
    return f"{w} × {h}   ·   {aspect}"


def preflight() -> tuple[dict[str, str], bool, str]:
    run = str(REPO_ROOT / "scripts/run-linux.sh")
    hw = {}
    try:
        for mode in ("--detect", "--check"):
            args = [run, mode]
            if mode == "--detect":
                args.extend(["--resolution", "auto"])
            result = subprocess.run(args, cwd=REPO_ROOT, capture_output=True, text=True, timeout=30)
            if mode == "--detect" and not result.returncode:
                hw = dict(tok.split("=", 1) for tok in result.stdout.split() if "=" in tok)
        return hw, result.returncode == 0, (result.stdout + result.stderr).strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return hw, False, str(exc)


class VodkaLauncherWindow(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="RadeonVI", default_width=920, default_height=760)
        self.proc: subprocess.Popen | None = None
        self.log_pos = 0
        self.active_log = DEFAULT_LOG_PATH
        self.lab_runs: list[dict] = []
        self.selected_run_idx = 0
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        toolbar_view = Adw.ToolbarView()
        self.toast_overlay.set_child(toolbar_view)

        header = Adw.HeaderBar()
        self.stack = Adw.ViewStack()
        switcher = Adw.ViewSwitcher(stack=self.stack, policy=Adw.ViewSwitcherPolicy.WIDE)
        header.set_title_widget(switcher)
        toolbar_view.add_top_bar(header)
        toolbar_view.set_content(self.stack)

        self._build_play_page()
        self._build_graphics_page()
        self._build_labs_page()
        self._build_paths_page()
        self._load_configs()
        self._refresh_lab_runs()
        self._refresh_checks()

        GLib.timeout_add(400, self._poll_process_and_log)

    def toast(self, msg: str) -> None:
        self.toast_overlay.add_toast(Adw.Toast.new(msg))

    def _data_dir(self) -> Path:
        env = effective_env()
        raw = env.get("LARP_DATA_LINUX") or str(DEFAULT_DATA_DIR)
        return Path(os.path.expandvars(os.path.expanduser(raw)))

    def _settings_ini_path(self) -> Path:
        return self._data_dir() / "7952987A" / "settings.ini"

    def _lab_runs_path(self) -> Path:
        return self._data_dir() / "lab_runs.json"

    def _build_play_page(self) -> None:
        page = Adw.PreferencesPage()
        launch = Adw.PreferencesGroup()
        top = Gtk.Box(spacing=12)
        name = Gtk.Label(label="RadeonVI", xalign=0, hexpand=True, css_classes=["title-1"])
        top.append(name)
        self.stop_btn = Gtk.Button(label="Stop", sensitive=False)
        self.stop_btn.connect("clicked", self._on_launch_action, ["__stop__"])
        top.append(self.stop_btn)
        self.play_btn = Gtk.Button(label="Play", width_request=140, css_classes=["suggested-action", "pill"])
        self.play_btn.connect("clicked", self._on_launch_action, [])
        top.append(self.play_btn)
        launch.add(top)
        page.add(launch)

        output = Adw.PreferencesGroup(title="Display")
        self.saved_picture = {}
        self.res_opts = [""] + RESOLUTIONS
        self.res_row = self._make_combo_row("Resolution", "Wide modes adjust the camera, HUD and map.",
                                             ["Automatic"] + [display_label(r) for r in RESOLUTIONS])
        self.res_row.connect("notify::selected", lambda *_: self._picture_summary(self.saved_picture))
        self.hdr_switch = Adw.SwitchRow(title="HDR10", subtitle="Requires a Wayland HDR display.")
        save = Gtk.Button(label="Save display")
        save.connect("clicked", self._save_display)
        output.set_header_suffix(save)
        output.add(self.res_row)
        output.add(self.hdr_switch)
        self.picture = Adw.ActionRow(title="Graphics", activatable=True)
        self.picture.add_suffix(Gtk.Image(icon_name="go-next-symbolic"))
        self.picture.connect("activated", lambda *_: self.stack.set_visible_child_name("graphics"))
        output.add(self.picture)
        page.add(output)

        system = Adw.PreferencesGroup(title="System")
        self.recheck = Gtk.Button(icon_name="view-refresh-symbolic", tooltip_text="Check again")
        self.recheck.connect("clicked", lambda *_: self._refresh_checks())
        system.set_header_suffix(self.recheck)
        self.status = Adw.ExpanderRow(title="Checking your system…")
        self.details = Gtk.Label(xalign=0, selectable=True, wrap=True, css_classes=["monospace", "caption"])
        self.status.add_row(self.details)
        system.add(self.status)
        page.add(system)

        tools = Adw.PreferencesGroup(title="Session")
        actions = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, homogeneous=True, max_children_per_line=3)
        for label, fn in [
            ("Benchmark", lambda b: self._on_launch_action(b, ["__bench__"])),
            ("Open saves", self._on_open_saves),
            ("Back up saves", self._on_backup_saves),
        ]:
            button = Gtk.Button(label=label)
            button.connect("clicked", fn)
            actions.append(button)
        tools.add(actions)
        page.add(tools)
        self.stack.add_titled_with_icon(page, "play", "Play", "media-playback-start-symbolic")

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, margin_top=12, margin_bottom=12,
                      margin_start=12, margin_end=12)
        util = Gtk.Box(spacing=8)
        for label, cb in [("Check log", self._on_verify_log), ("Clear view", self._on_clear_log)]:
            b = Gtk.Button(label=label)
            b.connect("clicked", cb)
            util.append(b)
        box.append(util)
        self.log_buffer = Gtk.TextBuffer()
        self.log_view = Gtk.TextView(buffer=self.log_buffer, editable=False, monospace=True,
                                     wrap_mode=Gtk.WrapMode.WORD_CHAR)
        box.append(Gtk.ScrolledWindow(vexpand=True, hexpand=True, child=self.log_view))
        self.stack.add_titled_with_icon(box, "log", "Log", "utilities-terminal-symbolic")

    def _refresh_checks(self) -> None:
        if not self.recheck.get_sensitive():
            return
        self.recheck.set_sensitive(False)
        def run():
            GLib.idle_add(self._show_checks, *preflight())
        threading.Thread(target=run, daemon=True).start()

    def _show_checks(self, hw, ok, report):
        self.recheck.set_sensitive(True)
        self.hw = hw
        self.status.set_title("Ready to play" if ok else "Check setup")
        self.details.set_text(report)
        info = [hw.get("gen", "").upper()]
        if hw.get("vram_mb", "").isdigit():
            info.append(f"{int(hw['vram_mb']) / 1024:.1f} GiB VRAM")
        if hw.get("mesa"):
            info.append("Mesa " + hw["mesa"])
        self._picture_summary(self.saved_picture)
        self.direct_switch.set_sensitive(hw.get("rebar") == "1" or self.direct_switch.get_active())
        self.status.set_subtitle("  ·  ".join(filter(None, info)) or "Expand for details")
        self.status.set_expanded(not ok)
        return False

    def _display_values(self):
        return {
            "LARP_RESOLUTION": self._get_combo_value(self.res_row, self.res_opts),
            "LARP_HDR": "1" if self.hdr_switch.get_active() else "0",
        }

    def _save_display(self, _btn):
        save_env_file(LINUX_ENV_PATH, self._display_values())
        self._refresh_checks()
        self.toast("Display settings saved")

    def _picture_summary(self, ini):
        self.saved_picture = ini
        size = self._display_values()["LARP_RESOLUTION"] or getattr(self, "hw", {}).get("res")
        upscaler, mode = ini.get("upscaler", "fsr"), ini.get("upscaler_mode", "quality")
        values = ["Upscaling off" if upscaler == "off" else f"{upscaler.upper()} {mode.title()}"]
        if size in RESOLUTIONS:
            render = fsr_render_size(size, mode) + " → " if upscaler == "fsr" and mode in FSR_SCALES else ""
            self.res_row.set_subtitle(render + size.replace("x", " × "))
        else:
            self.res_row.set_subtitle("Wide modes adjust the camera, HUD and map.")
        if ini.get("frame_rate"):
            values.append(ini["frame_rate"] + " FPS")
        if ini.get("frame_generation", "off") != "off":
            values.append(ini["frame_generation"] + " frame generation")
        self.picture.set_subtitle("  ·  ".join(values))

    def _make_combo_row(self, title: str, subtitle: str, options: list[str]) -> Adw.ComboRow:
        row = Adw.ComboRow(title=title, subtitle=subtitle)
        row.set_model(Gtk.StringList.new(options))
        return row

    def _set_combo_value(self, row: Adw.ComboRow, options: list[str], value: str) -> None:
        if value in options:
            row.set_selected(options.index(value))

    def _get_combo_value(self, row: Adw.ComboRow, options: list[str]) -> str:
        idx = row.get_selected()
        return options[idx] if 0 <= idx < len(options) else options[0]

    def _build_graphics_page(self) -> None:
        scroll = Gtk.ScrolledWindow(vexpand=True)
        clamp = Adw.Clamp(maximum_size=760)
        scroll.set_child(clamp)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        clamp.set_child(box)

        profiles = Adw.PreferencesGroup(title="FSR presets", description="Adjusts render scale, sharpening and texture detail. Save to apply.")
        buttons = Gtk.Box(homogeneous=True, spacing=8)
        for mode in ("quality", "balanced", "performance"):
            button = Gtk.Button(label=mode.title())
            button.connect("clicked", self._apply_fsr, mode)
            buttons.append(button)
        profiles.add(buttons)
        box.append(profiles)

        ini_group = Adw.PreferencesGroup(title="In-Game Settings (settings.ini)", description="Synced with the in-game F10 menu")
        self.fps_opts = ["30", "40", "60", "20"]
        self.fps_row = self._make_combo_row("Frame-rate cap", "Target game clock and frame interval", self.fps_opts)
        self.upscaler_opts = ["fsr", "xess", "off"]
        self.upscaler_row = self._make_combo_row("Upscaler", "AMD FSR (3.1 / 4) or Intel XeSS", self.upscaler_opts)
        self.fsr4_opts = ["auto", "off", "int8", "int8_lite", "int8_rdna2", "fp8"]
        self.fsr4_row = self._make_combo_row("FSR Version (LARP_FSR4)", "Auto-selects per GPU tier or forces FSR 3.1 / 4 mode", self.fsr4_opts)
        self.mode_opts = list(FSR_SCALES)
        self.mode_row = self._make_combo_row("Upscaler mode", "Internal render scale ratio", self.mode_opts)
        self.sharp_opts = ["off"] + [f"0.{i}" for i in range(1, 10)] + ["1"]
        self.sharp_row = self._make_combo_row("Sharpening", "RCAS / CAS sharpening strength", self.sharp_opts)
        self.fg_opts = ["off", "2x"]
        self.fg_row = self._make_combo_row("Frame Generation", "Double displayed frames (2x)", self.fg_opts)
        self.fg_backend_opts = ["fsr", "xess"]
        self.fg_backend_row = self._make_combo_row("Frame Generator", "FSR 3.1 FG or XeSS FG", self.fg_backend_opts)

        for r in (self.fps_row, self.upscaler_row, self.fsr4_row, self.mode_row, self.sharp_row, self.fg_row, self.fg_backend_row):
            ini_group.add(r)
        box.append(ini_group)

        amd_group = Adw.PreferencesGroup(title="Linux + AMD Tuning (linux.env)")
        self.paper_white_row = Adw.SpinRow.new_with_range(80, 500, 10)
        self.paper_white_row.set_title("HDR Paper White (nits)")
        self.overlay_switch = Adw.SwitchRow(title="Show Live FPS / 1% / 0.1% Overlay", subtitle="Displays VODKA performance panel at startup (F9 toggles in-game)")
        self.mip_opts = ["off", "auto-soft", "auto"]
        self.mip_row = self._make_combo_row("Mip LOD Bias", "Negative LOD bias compensation for upscalers", self.mip_opts)
        self.aniso_opts = ["off", "2", "4", "8", "16"]
        self.aniso_row = self._make_combo_row("Anisotropic filtering", "Minimum for eligible textures at steep angles. Off keeps the original filtering.", self.aniso_opts)
        self.direct_switch = Adw.SwitchRow(title="Direct buffer writes (experimental)", sensitive=False,
                                           subtitle="Requires Resizable BAR. Busy buffers still use queued copies.")
        self.async_switch = Adw.SwitchRow(title="Async Compute", subtitle="Offload compute passes onto dedicated compute queue")
        self.rt_opts = ["all", "top", "off"]
        self.rt_row = self._make_combo_row("RT Fast Trace", "Ray-query fast trace mode", self.rt_opts)
        self.weather_switch = Adw.SwitchRow(title="Weather / Heat Shimmer Fix", subtitle="Series X atmosphere parity fix")
        self.reaper_switch = Adw.SwitchRow(title="Async D3D12 Resource Reaper", subtitle="Offload resource release during camera turns")

        for r in (
            self.paper_white_row,
            self.overlay_switch,
            self.mip_row,
            self.aniso_row,
            self.async_switch,
            self.direct_switch,
            self.rt_row,
            self.weather_switch,
            self.reaper_switch,
        ):
            amd_group.add(r)
        box.append(amd_group)

        save_btn = Gtk.Button(label="Save Graphics & Tuning")
        save_btn.add_css_class("suggested-action")
        save_btn.connect("clicked", self._on_save_graphics)
        box.append(save_btn)

        self.stack.add_titled_with_icon(scroll, "graphics", "Graphics", "applications-graphics-symbolic")

    def _build_labs_page(self) -> None:
        scroll = Gtk.ScrolledWindow(vexpand=True)
        clamp = Adw.Clamp(maximum_size=820)
        scroll.set_child(clamp)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        clamp.set_child(box)

        info_banner = Adw.Banner(
            title="PortWatch Lab (portwatch-vi.xyz/lab): 4K output from 1440p FSR Quality, RT on, no frame generation. "
            "Record a 5-minute evidence session, then file the report by hand with portwatch-frames.csv as the frame log.",
            revealed=True,
        )
        box.append(info_banner)

        runner_row = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=2)
        for label, preset_args, css in [
            ("4K RT · FSR Quality", ["--preset", "portwatch-rt", "--hdr"], "suggested-action"),
            (
                "Record evidence · 5 min",
                ["--preset", "portwatch-rt", "--portwatch-evidence", "--evidence-minutes", "5"],
                None,
            ),
            ("4K HDR · Balanced + FG", ["--preset", "4k-hdr-fg", "--4k", "--hdr", "--fg", "2x"], None),
        ]:
            b = Gtk.Button(label=label)
            if css:
                b.add_css_class(css)
            b.connect("clicked", self._on_run_lab_preset, preset_args)
            runner_row.append(b)
        refresh_btn = Gtk.Button(label="Refresh Runs")
        refresh_btn.connect("clicked", lambda _b: self._refresh_lab_runs())
        runner_row.append(refresh_btn)
        box.append(runner_row)

        self.labs_list_group = Adw.PreferencesGroup(
            title="Recorded Lab Runs (lab_runs.json)",
            description="Click a run to select it for Export, Markdown Copy, or Endpoint Upload",
        )
        self.lab_rows: list[Adw.ActionRow] = []
        box.append(self.labs_list_group)

        export_group = Adw.PreferencesGroup(
            title="Export and PortWatch Submission",
            description="PortWatch Lab reports are filed by hand at portwatch-vi.xyz/lab (#report): attach portwatch-frames.csv "
            "from the exported bundle as the frame-time log and post a 4K screenshot in the Lab's #evidence channel. "
            "playability.minixs.dev is a separate site that only takes official signed MiniXS releases.",
        )
        self.labs_url_row = Adw.EntryRow(title="Custom Labs Upload Endpoint URL (optional)")
        export_group.add(self.labs_url_row)
        box.append(export_group)

        act_row = Gtk.FlowBox(selection_mode=Gtk.SelectionMode.NONE, max_children_per_line=3)
        for label, cb, css in [
            ("Export ZIP", self._on_export_lab_zip, "suggested-action"),
            ("Copy Markdown", self._on_copy_lab_md, None),
            ("Upload Selected Run", self._on_upload_lab_run, None),
            ("Open PortWatch Lab", self._on_open_portal, None),
            ("Open PortWatch VI", self._on_open_portwatch_vi, None),
        ]:
            b = Gtk.Button(label=label)
            if css:
                b.add_css_class(css)
            b.connect("clicked", cb)
            act_row.append(b)
        box.append(act_row)

        self.stack.add_titled_with_icon(scroll, "labs", "PortWatch Lab", "utilities-system-monitor-symbolic")

    def _build_paths_page(self) -> None:
        scroll = Gtk.ScrolledWindow(vexpand=True)
        clamp = Adw.Clamp(maximum_size=760)
        scroll.set_child(clamp)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        clamp.set_child(box)

        group = Adw.PreferencesGroup(title="Paths (linux.env)", description="Local paths stay untracked outside git")
        self.path_entries: dict[str, Adw.EntryRow] = {}
        for key, title in [
            ("GAME_DIR", "Game folder (contains game_scarlett_master.exe)"),
            ("PROTON_DIR", "GE-Proton Folder"),
            ("MESA_ICD", "Mesa RADV ICD JSON (optional)"),
            ("VKD3D_DLL_DIR", "Custom vkd3d-proton build (optional; default: Proton's own vkd3d-proton)"),
            ("VODKA_RUNTIME_DIR", "Runtime DLLs Folder (fsr/xess/SDL3.dll)"),
            ("LARP_DATA_LINUX", "Runtime Data / Saves Folder"),
            ("LARP_CACHE_LINUX", "Shader and Pipeline Cache Folder"),
        ]:
            row = Adw.EntryRow(title=title)
            browse = Gtk.Button(icon_name="folder-open-symbolic", tooltip_text="Browse",
                                valign=Gtk.Align.CENTER, css_classes=["flat"])
            browse.connect("clicked", self._browse_path, row, key == "MESA_ICD")
            row.add_suffix(browse)
            group.add(row)
            self.path_entries[key] = row
        box.append(group)

        row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8)
        save_btn = Gtk.Button(label="Save Paths")
        save_btn.add_css_class("suggested-action")
        save_btn.connect("clicked", self._on_save_paths)
        build_btn = Gtk.Button(label="Build vodka.exe & Shaders")
        build_btn.connect("clicked", self._on_build_engine)
        desk_btn = Gtk.Button(label="Install Desktop Shortcut")
        desk_btn.connect("clicked", self._on_install_desktop)
        for b in (save_btn,) if READ_ONLY_INSTALL else (save_btn, build_btn, desk_btn):
            row.append(b)
        box.append(row)

        self.stack.add_titled_with_icon(scroll, "paths", "Setup", "applications-system-symbolic")

    def _load_configs(self) -> None:
        ini = parse_settings_ini(self._settings_ini_path())
        self._set_combo_value(self.fps_row, self.fps_opts, ini.get("frame_rate", "60"))
        self._set_combo_value(self.upscaler_row, self.upscaler_opts, ini.get("upscaler", "fsr"))
        self._set_combo_value(self.mode_row, self.mode_opts, ini.get("upscaler_mode", "quality"))
        self._set_combo_value(self.sharp_row, self.sharp_opts, ini.get("upscaler_sharpening", "0.2"))
        self._set_combo_value(self.fg_row, self.fg_opts, ini.get("frame_generation", "off"))
        self._set_combo_value(self.fg_backend_row, self.fg_backend_opts, ini.get("frame_generator", "fsr"))

        env = effective_env()
        self._set_combo_value(self.fsr4_row, self.fsr4_opts, env.get("LARP_FSR4", "auto"))
        self._set_combo_value(self.res_row, self.res_opts, env.get("LARP_RESOLUTION", "").lower())
        hdr_default = os.environ.get("LARP_HDR") or ("1" if os.environ.get("WAYLAND_DISPLAY") else "0")
        self.hdr_switch.set_active(env.get("LARP_HDR", hdr_default) == "1")
        self._picture_summary(ini)
        self.paper_white_row.set_value(float(env.get("LARP_HDR_PAPER_WHITE", "150")))
        self.overlay_switch.set_active(env.get("LARP_PERF_OVERLAY", "0") not in ("0", "off"))
        self._set_combo_value(self.mip_row, self.mip_opts, env.get("LARP_MIP_BIAS", "auto-soft"))
        self._set_combo_value(self.aniso_row, self.aniso_opts, env.get("LARP_ANISO_MIN", "off"))
        self.direct_switch.set_active(env.get("LARP_OBJECT_DIRECT") == "1")
        self.async_switch.set_active(env.get("LARP_ASYNC_COMPUTE", "1") != "0")
        self._set_combo_value(self.rt_row, self.rt_opts, env.get("LARP_RT_FAST_TRACE", "all"))
        self.weather_switch.set_active(env.get("LARP_WEATHER_FIX", "1") != "0")
        self.reaper_switch.set_active(env.get("LARP_OPT_RELEASE_HELD", "1") != "0")
        self.labs_url_row.set_text(env.get("LABS_UPLOAD_URL", ""))

        defaults = {
            "LARP_DATA_LINUX": str(DEFAULT_DATA_DIR),
            "LARP_CACHE_LINUX": str(DEFAULT_CACHE_DIR),
        }
        for k, row in self.path_entries.items():
            row.set_text(env.get(k, defaults.get(k, "")))

    def _refresh_lab_runs(self) -> None:
        for row in self.lab_rows:
            self.labs_list_group.remove(row)
        self.lab_rows.clear()
        self.lab_runs = []
        lab_path = self._lab_runs_path()
        if lab_path.exists():
            try:
                loaded = json.loads(lab_path.read_text(encoding="utf-8"))
                if isinstance(loaded, list):
                    self.lab_runs = loaded
            except Exception:
                self.lab_runs = []
        if not self.lab_runs:
            empty = Adw.ActionRow(title="No Lab Runs recorded yet", subtitle="Click a PortWatch Lab button above to run an automated benchmark")
            self.labs_list_group.add(empty)
            self.lab_rows.append(empty)
            return
        self.selected_run_idx = min(self.selected_run_idx, len(self.lab_runs) - 1)
        for idx, run in enumerate(self.lab_runs[:15]):
            cfg = run.get("settings_summary", {})
            perf = run.get("performance", {})
            stab = run.get("stability", {})
            spin = perf.get("spin", {})
            prefix = "● " if idx == self.selected_run_idx else ""
            title = f"{prefix}{run.get('preset', 'custom')}  •  {cfg.get('resolution', '?')} {cfg.get('display', '')} ({cfg.get('upscaler', '?')}, FG: {cfg.get('frame_gen', 'Off')})"
            mem = run.get("memory") or {}
            pwr = run.get("portwatch") or {}
            conf = pwr.get("conformance")
            pw_state = "" if not conf else ("  |  PortWatch: ok" if conf.get("ok") else "  |  PortWatch: rule not met")
            if (pwr.get("frame_log") or {}).get("ok"):
                pw_state += f", log {(pwr.get('in_world_secs') or 0) / 60:.1f} min"
            sub = (
                f"Avg: {perf.get('avg_fps', '?')} FPS  |  1% Low: {perf.get('p1_low_fps', '?')}  |  0.1% Low: {perf.get('p01_low_fps', '?')}  |  "
                f"Spin: {spin.get('avg_fps', '?')} FPS  |  VRAM: {mem.get('vram_peak_gib', '?')} GB  |  Errors: {stab.get('critical_errors', 0)}"
                f"{pw_state}"
            )
            row = Adw.ActionRow(title=title, subtitle=sub, activatable=True)
            row.connect("activated", self._on_select_lab_run, idx)
            self.labs_list_group.add(row)
            self.lab_rows.append(row)

    def _on_select_lab_run(self, _row: Adw.ActionRow, idx: int) -> None:
        self.selected_run_idx = idx
        self._refresh_lab_runs()
        self.toast(f"Selected run {self.lab_runs[idx].get('id', idx)}")

    def _selected_run(self) -> dict | None:
        if 0 <= self.selected_run_idx < len(self.lab_runs):
            return self.lab_runs[self.selected_run_idx]
        return None

    def _on_run_lab_preset(self, _btn: Gtk.Button, preset_args: list[str]) -> None:
        if self.proc and self.proc.poll() is None:
            self.toast("A process is already running")
            return
        self.log_buffer.set_text("")
        self.log_pos = 0
        self.active_log = Path("/tmp/vodka_autobench.log")
        self.active_log.write_text("", encoding="utf-8")
        cmd = [sys.executable, str(REPO_ROOT / "scripts" / "auto-bench.py"), *preset_args, "--log", str(self.active_log)]
        self.proc = subprocess.Popen(cmd, start_new_session=True)
        self.stack.set_visible_child_name("log")
        self.toast("Starting benchmark…")

    def _on_export_lab_zip(self, _btn: Gtk.Button) -> None:
        run = self._selected_run()
        if not run:
            self.toast("No Lab Run selected")
            return
        zip_path = export_sanitized_zip(run, self._data_dir() / "exports")
        if portwatch_evidence_log(run):
            self.toast(f"Exported {zip_path.name}; file the report at {PORTWATCH_REPORT_URL} with portwatch-frames.csv")
        else:
            self.toast(f"Exported sanitized bundle: {zip_path.name} (no PortWatch frame log: not a conforming evidence run)")
        subprocess.Popen(["xdg-open", str(zip_path.parent)])

    def _on_copy_lab_md(self, _btn: Gtk.Button) -> None:
        run = self._selected_run()
        if not run:
            self.toast("No Lab Run selected")
            return
        md = format_markdown_report(run)
        Gdk.Display.get_default().get_clipboard().set(md)
        self.toast("Copied PortWatch Markdown report to clipboard")

    def _on_upload_lab_run(self, _btn: Gtk.Button) -> None:
        run = self._selected_run()
        if not run:
            self.toast("No Lab Run selected")
            return
        url = self.labs_url_row.get_text().strip()
        if not url:
            self.toast("Enter a Labs upload URL first (or use Export Sanitized Zip)")
            return
        save_env_file(LINUX_ENV_PATH, {"LABS_UPLOAD_URL": url})
        clean_run = _sanitize_run_record(run, has_log=False)
        payload = json.dumps(clean_run).encode("utf-8")
        req = urllib.request.Request(url, data=payload, headers={"Content-Type": "application/json"}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                self.toast(f"Uploaded run (HTTP {resp.status})")
        except urllib.error.URLError as e:
            self.toast(f"Upload failed: {e.reason}")

    def _on_open_portal(self, _btn: Gtk.Button) -> None:
        subprocess.Popen(["xdg-open", PORTWATCH_PORTAL_URL])

    def _on_open_portwatch_vi(self, _btn: Gtk.Button) -> None:
        subprocess.Popen(["xdg-open", PORTWATCH_VI_URL])

    def _append_log(self, text: str) -> None:
        end = self.log_buffer.get_end_iter()
        self.log_buffer.insert(end, text)
        count = self.log_buffer.get_line_count()
        if count > 3000:
            self.log_buffer.delete(self.log_buffer.get_start_iter(), self.log_buffer.get_iter_at_line(count - 3000)[1])
        self.log_view.scroll_to_iter(self.log_buffer.get_end_iter(), 0.0, False, 0.0, 0.0)

    def _on_launch_action(self, _btn: Gtk.Button, args: list[str]) -> None:
        if args == ["__stop__"]:
            if self.proc and self.proc.poll() is None:
                os.killpg(self.proc.pid, signal.SIGTERM)
                self.toast("Sent SIGTERM to game")
            else:
                self.toast("Game is not running")
            return
        if self.proc and self.proc.poll() is None:
            self.toast("A process is already running")
            return
        self.log_buffer.set_text("")
        self.log_pos = 0
        display = self._display_values()
        size = display["LARP_RESOLUTION"]
        flags = ["--hdr" if display["LARP_HDR"] == "1" else "--sdr"]
        if args == ["__bench__"]:
            size = size or getattr(self, "hw", {}).get("res")
            if not size:
                self.toast("Choose a resolution or wait for system detection")
                return
            ini = parse_settings_ini(self._settings_ini_path())
            self._on_run_lab_preset(_btn, ["--resolution", size, *flags, "--mode", ini.get("upscaler_mode", "quality"),
                                          "--upscaler", ini.get("upscaler", "fsr"), "--fg", ini.get("frame_generation", "off"),
                                          "--fg-backend", ini.get("frame_generator", "fsr"),
                                          "--fps-cap", ini.get("frame_rate", "60")])
            return
        flags.extend(["--resolution", size or "auto"])
        self.active_log = DEFAULT_LOG_PATH
        cmd = [str(REPO_ROOT / "scripts/run-linux.sh"), *flags, "--log", str(self.active_log)]
        self.active_log.write_text("", encoding="utf-8")
        self.proc = subprocess.Popen(cmd, start_new_session=True)
        self.toast("Starting game…")

    def _on_verify_log(self, _btn: Gtk.Button) -> None:
        res = subprocess.run([str(REPO_ROOT / "scripts" / "verify-log.sh"), str(self.active_log)], capture_output=True, text=True)
        self._append_log("\n" + res.stdout + res.stderr + "\n")
        self.toast("Log health check complete" if res.returncode == 0 else "Critical issues found in log")

    def _on_open_saves(self, _btn: Gtk.Button) -> None:
        saves = self._data_dir() / "7952987A"
        saves.mkdir(parents=True, exist_ok=True)
        subprocess.Popen(["xdg-open", str(saves)])

    def _on_backup_saves(self, _btn: Gtk.Button) -> None:
        src = self._data_dir() / "7952987A"
        if not src.exists():
            self.toast("No save folder found to back up")
            return
        dst = self._data_dir() / "backups" / f"7952987A-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
        shutil.copytree(src, dst, symlinks=False)
        self.toast(f"Backed up saves to {dst.name}")

    def _on_clear_log(self, _btn: Gtk.Button) -> None:
        self.log_buffer.set_text("")

    def _apply_fsr(self, _btn, mode):
        self._set_combo_value(self.upscaler_row, self.upscaler_opts, "fsr")
        self._set_combo_value(self.mode_row, self.mode_opts, mode)
        self._set_combo_value(self.sharp_row, self.sharp_opts, "0.2")
        self._set_combo_value(self.mip_row, self.mip_opts, "auto-soft" if mode == "quality" else "off")
        self.toast(f"FSR {mode.title()} selected. Save to apply.")

    def _on_save_graphics(self, _btn: Gtk.Button) -> None:
        if self.proc and self.proc.poll() is None:
            self.toast("Stop the current session before saving graphics")
            return
        save_settings_ini(
            self._settings_ini_path(),
            {
                "frame_rate": self._get_combo_value(self.fps_row, self.fps_opts),
                "upscaler": self._get_combo_value(self.upscaler_row, self.upscaler_opts),
                "upscaler_mode": self._get_combo_value(self.mode_row, self.mode_opts),
                "upscaler_sharpening": self._get_combo_value(self.sharp_row, self.sharp_opts),
                "frame_generation": self._get_combo_value(self.fg_row, self.fg_opts),
                "frame_generator": self._get_combo_value(self.fg_backend_row, self.fg_backend_opts),
            },
        )
        save_env_file(
            LINUX_ENV_PATH,
            {
                "LARP_FSR4": self._get_combo_value(self.fsr4_row, self.fsr4_opts),
                "LARP_HDR_PAPER_WHITE": str(int(self.paper_white_row.get_value())),
                "LARP_PERF_OVERLAY": "1" if self.overlay_switch.get_active() else "0",
                "LARP_MIP_BIAS": self._get_combo_value(self.mip_row, self.mip_opts),
                "LARP_ANISO_MIN": self._get_combo_value(self.aniso_row, self.aniso_opts),
                "LARP_OBJECT_DIRECT": "1" if self.direct_switch.get_active() else "0",
                "LARP_ASYNC_COMPUTE": "1" if self.async_switch.get_active() else "0",
                "LARP_RT_FAST_TRACE": self._get_combo_value(self.rt_row, self.rt_opts),
                "LARP_WEATHER_FIX": "1" if self.weather_switch.get_active() else "0",
                "LARP_OPT_RELEASE_HELD": "1" if self.reaper_switch.get_active() else "0",
            },
        )
        self._picture_summary(parse_settings_ini(self._settings_ini_path()))
        self.toast("Graphics saved")

    def _browse_path(self, _btn, row, is_file):
        action = Gtk.FileChooserAction.OPEN if is_file else Gtk.FileChooserAction.SELECT_FOLDER
        chooser = Gtk.FileChooserNative.new(row.get_title(), self, action, "Select", "Cancel")

        def selected(dialog, response):
            if response == Gtk.ResponseType.ACCEPT and (file := dialog.get_file()):
                if file.get_path():
                    row.set_text(file.get_path())
            dialog.destroy()

        chooser.connect("response", selected)
        chooser.show()

    def _on_save_paths(self, _btn: Gtk.Button) -> None:
        current = effective_env()
        updates = {k: row.get_text().strip() for k, row in self.path_entries.items()
                   if row.get_text().strip() != current.get(k, "")}
        save_env_file(LINUX_ENV_PATH, updates)
        self._load_configs()
        self._refresh_checks()
        self._refresh_lab_runs()
        self.toast("Paths saved")

    def _on_build_engine(self, _btn: Gtk.Button) -> None:
        if self.proc and self.proc.poll() is None:
            self.toast("Another process is running")
            return
        self.active_log = Path("/tmp/vodka_build.log")
        self.active_log.write_text("", encoding="utf-8")
        self.log_pos = 0
        self.log_buffer.set_text("")
        with self.active_log.open("w") as log:
            self.proc = subprocess.Popen([str(REPO_ROOT / "scripts/build-linux.sh")],
                                         stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        self.stack.set_visible_child_name("log")
        self.toast("Building vodka.exe & DXIL shaders...")

    def _on_install_desktop(self, _btn: Gtk.Button) -> None:
        res = subprocess.run([str(REPO_ROOT / "scripts" / "install-desktop.sh")], capture_output=True, text=True)
        self.toast(res.stdout.strip() or "Desktop entry installed")

    def _poll_process_and_log(self) -> bool:
        if self.active_log.exists():
            try:
                with self.active_log.open("r", encoding="utf-8", errors="replace") as f:
                    f.seek(self.log_pos)
                    chunk = f.read(65536)
                    self.log_pos = f.tell()
                if chunk:
                    self._append_log(chunk)
            except OSError:
                pass
        if self.proc and self.proc.poll() is not None:
            rc = self.proc.returncode
            self.proc = None
            self._refresh_checks()
            self._refresh_lab_runs()
            self._picture_summary(parse_settings_ini(self._settings_ini_path()))
            self.toast(f"Process exited (code {rc})")
        self.play_btn.set_sensitive(self.proc is None)
        self.stop_btn.set_sensitive(self.proc is not None)
        return True


class VodkaApp(Adw.Application):
    def __init__(self):
        super().__init__(application_id="io.github.vodka_linux_amd.Launcher", flags=Gio.ApplicationFlags.FLAGS_NONE)

    def do_activate(self) -> None:
        win = self.props.active_window or VodkaLauncherWindow(self)
        win.present()


def main() -> int:
    return VodkaApp().run(sys.argv)


if __name__ == "__main__":
    sys.exit(main())
