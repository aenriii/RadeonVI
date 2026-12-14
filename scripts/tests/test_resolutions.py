"""Resolution handling from the CLI through the benchmark report."""
import contextlib
import importlib.util
import io
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("bench", ROOT / "scripts/auto-bench.py")
bench = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(bench)


class ResolutionTests(unittest.TestCase):
    def test_sizes_match_the_title_menu(self):
        src = (ROOT / "crates/larp-game/src/settings.rs").read_text()
        menu = re.findall(r'c\("(\d+x\d+)", size\(', src)
        sizes = (ROOT / "scripts/lib/resolutions.txt").read_text().split()
        self.assertEqual(menu, sizes)
        for size in sizes:
            with patch.object(sys, "argv", ["bench", "--resolution", size.upper()]):
                self.assertEqual(bench.parse_args().res, size)

    def test_tier_default_fits_the_display(self):
        def fit(display, want):
            cmd = 'source scripts/lib/hwdetect.sh; hw_fit_resolution "$1" "$2" scripts/lib/resolutions.txt'
            out = subprocess.run(["bash", "-c", cmd, "fit", display, want], cwd=ROOT, capture_output=True, text=True)
            return out.stdout.strip()
        self.assertEqual(fit("1920x1080", "2560x1440"), "1920x1080")
        self.assertEqual(fit("3840x2160", "2560x1440"), "2560x1440")
        self.assertEqual(fit("1366x768", "2560x1440"), "1280x720")
        self.assertEqual(fit("2560x1080", "3840x2160"), "2560x1080")
        self.assertEqual(fit("800x600", "1920x1080"), "")

    def test_display_size_prefers_the_primary_output(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp) / "xrandr"
            fake.write_text(
                "#!/bin/sh\ncat <<'EOF'\n"
                "Screen 0: minimum 16 x 16, current 5206 x 1080, maximum 32767 x 32767\n"
                "DP-1 connected 1920x1080+0+0 (normal left inverted right x axis y axis) 700mm x 400mm\n"
                "DP-2 disconnected (normal left inverted right x axis y axis)\n"
                "HDMI-A-1 connected primary 2560x1440+1920+0 (normal) 530mm x 290mm\n"
                "EOF\n"
            )
            fake.chmod(0o755)
            cmd = 'source scripts/lib/hwdetect.sh; hw_display_size "$1"'
            out = subprocess.run(["bash", "-c", cmd, "size", str(fake)], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(out.stdout.strip(), "2560x1440")
            broken = Path(tmp) / "broken-xrandr"
            broken.write_text("#!/bin/sh\nexit 127\n")
            broken.chmod(0o755)
            env = dict(os.environ, PATH=f"{tmp}:{os.environ['PATH']}")
            out = subprocess.run(["bash", "-c", cmd, "size", str(broken)], cwd=ROOT, capture_output=True, text=True, env=env)
            self.assertEqual(out.stdout.strip(), "2560x1440")
            fake.write_text(fake.read_text().replace(" primary", ""))
            out = subprocess.run(["bash", "-c", cmd, "size", str(fake)], cwd=ROOT, capture_output=True, text=True)
            self.assertEqual(out.stdout.strip(), "1920x1080")

    def test_wide_output_is_not_portwatch_evidence(self):
        args = ["bench", "--preset", "portwatch-rt", "--resolution", "3440x1440", "--portwatch-evidence"]
        with patch.object(sys, "argv", args), contextlib.redirect_stderr(io.StringIO()) as err:
            with self.assertRaises(SystemExit):
                bench.parse_args()
            self.assertIn("requires the 4K", err.getvalue())

    def test_last_actual_output_and_render_size(self):
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / "game.log"
            log.write_text("swap chain: presenting to a window width=3840 height=2160 format=28\n"
                           "swap chain: presenting to a window width=3440 height=1440 format=28\n"
                           "FSR: max_render=2288x960 max_upscale=3440x1440\n")
            health = bench.parse_log_health(log)
            self.assertEqual(health["output_size"], "3440x1440")
            self.assertEqual(health["max_render"], "2288x960")

    def test_saved_settings_shortcuts_auto_and_invalid_sizes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            scripts = root / "scripts"
            shutil.copytree(ROOT / "scripts/lib", scripts / "lib")
            run = shutil.copy(ROOT / "scripts/run-linux.sh", scripts)
            (root / "linux.env").write_text("LARP_RESOLUTION=3440X1440\nLARP_OBJECT_DIRECT=1\nLARP_PERF_OVERLAY=simple\nLARP_ANISO_MIN=8\n")
            env = dict(PATH=os.environ["PATH"], HOME=tmp, LARP_HW_TIER="t2", HW_MESA_VERSION="26.3.2")
            def launch(*args):
                return subprocess.run([run, "--print-env", *args], env=env, text=True, capture_output=True)
            saved = launch()
            self.assertIn("LARP_RESOLUTION=3440x1440\n", saved.stdout, saved.stderr)
            self.assertIn("LARP_OBJECT_DIRECT=1\n", saved.stdout)
            self.assertIn("LARP_PERF_OVERLAY=simple\n", saved.stdout)
            self.assertIn("LARP_ANISO_MIN=8\n", saved.stdout)
            self.assertIn("LARP_ANISO_MIN=16\n", launch("--aniso", "16").stdout)
            self.assertNotIn("LARP_ANISO_MIN=", launch("--aniso", "off").stdout)
            self.assertEqual(launch("--aniso", "32").returncode, 2)
            for args, size in [(("--4k",), "3840x2160"), (("--1440p",), "2560x1440"),
                               (("--resolution", "auto"), "2560x1440"),
                               (("--resolution", "5120X1440", "--", "--4k"), "5120x1440")]:
                self.assertIn(f"LARP_RESOLUTION={size}\n", launch(*args).stdout)
            self.assertEqual(launch("--resolution", "5000x1111").returncode, 2)
