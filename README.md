<p align="center">
  <img src=".github/assets/banner.svg" alt="RadeonVI — Xbox Series compatibility layer for Linux on AMD Radeon" width="100%">
</p>

<div align="center">

![Platform](https://img.shields.io/badge/Platform-Linux%20(Wayland%20%7C%20X11)-blue?logo=linux&logoColor=white)
![GPU](https://img.shields.io/badge/GPU-AMD%20RDNA%202%20%7C%20RDNA%203%20%7C%20RDNA%204-ED1C24?logo=amd&logoColor=white)
![Driver](https://img.shields.io/badge/Driver-Mesa%20RADV%20%2B%20GE--Proton-ff6b35)
![License](https://img.shields.io/github/license/Andbal23/RadeonVI)
[![Stars](https://img.shields.io/github/stars/Andbal23/RadeonVI?style=social)](https://github.com/Andbal23/RadeonVI/stargazers)
![Views](https://komarev.com/ghpvc/?username=Andbal23&repo=RadeonVI&label=Views&color=ec4899)

**[🐧 Linux + AMD Architecture & Tuning](README-LINUX-AMD.md)** · **[☕ Buy Me a Coffee](https://www.buymeacoffee.com/andbal)** · **[❤️ Ko-fi](https://ko-fi.com/andbal)**

</div>

---

**RadeonVI** is an Xbox Series Direct3D 12 compatibility layer for Linux on AMD Radeon GPUs. It uses GE-Proton, vkd3d-proton and Mesa RADV. The project is based on [VODKA](https://github.com/skuza-oss/vodka), which builds on the work of the larp and VIctory communities.

## Platform support

> **RadeonVI runs on Linux with AMD Radeon GPUs.** It is not a Windows build and it does not target NVIDIA or Intel GPUs.

| | Supported |
| --- | --- |
| **Operating system** | **Linux** (x86_64, Wayland or X11) |
| **GPU vendor** | **AMD Radeon**: RDNA 2 / RDNA 3 / RDNA 4 (RX 6000 / 7000 / 9000 series) |
| **Graphics driver** | Mesa RADV (Vulkan), through GE-Proton and vkd3d-proton |
| **Tested configuration** | Radeon RX 6800 XT 16 GB (RDNA 2), Ryzen 7 5700X, Arch/CachyOS Linux, Mesa 26.3.2, GE-Proton11-18 |
| **PortWatch Lab** | Listed as `Andbal23/RadeonVI` (Linux + AMD); `./scripts/run-linux.sh --portwatch` runs the Lab's settings: 4K FSR Quality, hardware ray tracing on, frame generation off |

Other RDNA 2/3/4 cards and distributions are expected to work but are not part of the tested configuration above.

The Linux launcher offers six ultrawide presets, FSR controls and an experimental direct buffer upload option. [Read the fork comparison and ultrawide test results](docs/ultrawide-amd.md).

You supply your own game files and any required vendor runtimes. The engine bundles contain the compatibility layer, replacement shaders, launch scripts and documentation.

---

## Downloads

- [English launcher AppImage](https://github.com/Andbal23/RadeonVI-Launcher/releases/latest/download/RadeonVI-Launcher-x86_64.AppImage)
- [Linux engine bundles and SHA256SUMS](https://github.com/Andbal23/RadeonVI/releases/latest)

Make the AppImage executable, start it and choose the engine in Setup. Game files and vendor runtimes are supplied separately. The GTK launcher below is available in source checkouts.

## Linux and AMD features

| Area | RadeonVI |
| --- | --- |
| Build | Linux cross-build with separate 1M and 2M replacement DXIL packs (plus prebuilt engine tarballs) |
| Graphics | RDNA 2/3/4 shader lowering, quad-mask variants, shared RayQuery, FSR 3.1.6 & auto FSR 4 (FP8/INT8) |
| Streaming | Stripe-guarded ReBAR heap writes, optional direct buffer writes, per-slice texture scratch reuse & `LARP_GPU_PERF` DPM lock |
| Display | Wayland HDR10 (with `--sdr` for SDR monitors), 16:10, ultrawide and 32:9 output, with separate UI sizing |
| Desktop | AppImage & GTK4 launcher, setup checks, benchmark history, log verification and PortWatch Lab exports |

---

## Quick Start (Linux)

### Option A: Prebuilt Release (AppImage Launcher + Engine Tarball — Recommended for Testers)
1. **Prerequisites:**
   - **GPU:** AMD Radeon RX 6000 / 7000 / 9000 series (**RDNA 2 / RDNA 3 / RDNA 4**, 16 GB VRAM recommended for 4K) with **Resizable BAR (Smart Access Memory)** enabled in BIOS and up-to-date **Mesa RADV** (`vulkan-radeon`).
   - **Proton:** **GE-Proton 11+** (tested with `GE-Proton11-18`; provides `ntsync`, `winewayland.drv`, and `VkLayer_GE_hdr_colorspace` for native HDR10).
2. **Download Launcher & Engine Bundle:**
   - Download the [RadeonVI Launcher AppImage](https://github.com/Andbal23/RadeonVI-Launcher/releases/latest/download/RadeonVI-Launcher-x86_64.AppImage) (`chmod +x RadeonVI-Launcher-x86_64.AppImage && ./RadeonVI-Launcher-x86_64.AppImage`).
   - Download the latest `RadeonVI-engine-linux-x86_64-*.tar.zst` (or `.tar.xz`) from [Releases](https://github.com/Andbal23/RadeonVI/releases/latest), or let the Launcher fetch/install it in **Setup**.
3. **Fetch Runtimes & Check Readiness:**
   - Fetch and SHA-256 verify the 3 AMD FidelityFX SDK 2.4.0 DLLs into `$VODKA_RUNTIME_DIR/fsr` (defaults to `<engine-dir>/fsr`):
     ```bash
     ./scripts/get-runtimes-linux.sh
     ```
   - *(Optional for non-RDNA2 hardware ray tracing)* Place a native 64-bit Microsoft `d3dcompiler_47.dll` in `$VODKA_RUNTIME_DIR` (`run-linux.sh` auto-syncs it into the prefix's `system32` on launch; RDNA 2 dGPUs keep HW-RT on via `LARP_RT_COPY_SRV=1` even with Wine's builtin).
   - Run the non-destructive readiness check (verifies Proton, vkd3d-proton, DXVK, `d3dcompiler_47`, ReBAR, FSR DLLs, hardware tier, FSR 4 mode, and `LARP_GPU_PERF` status):
     ```bash
     ./scripts/run-linux.sh --check
     ```
4. **Launch:** Use the AppImage Launcher's **Play** button, or launch from CLI (under Wayland, HDR10 is the default; pass `--sdr` on SDR displays):
   ```bash
   ./scripts/run-linux.sh --portwatch        # PortWatch 4K FSR Quality, HW-RT on, FG off
   ./scripts/run-linux.sh --portwatch --sdr  # Same on a Wayland SDR or X11 display
   ./scripts/run-linux.sh --4k --hdr --hud   # 4K HDR10 with MangoHud (Shift_R+F12 toggles MangoHud, F9 toggles in-engine HUD)
   ```

### Option B: Build from Source
- **Build Toolchain:** `rustup` (`x86_64-pc-windows-msvc` target), `clang`, `lld`, `llvm`, Linux `dxc`, and an MSVC/Windows SDK sysroot (`MSVC_SDK`).
- **Source GTK4 Launcher (optional):** Python 3 with `python-gobject`, `gtk4`, and `libadwaita`.

```bash
# 1. Compile vodka.exe (-C target-cpu=x86-64-v3) & both 1M / 2M replacement DXIL packs
./scripts/build-linux.sh

# 2. Fetch FidelityFX SDK 2.4.0 DLLs into $VODKA_RUNTIME_DIR/fsr (or repo root)
./scripts/get-runtimes-linux.sh

# 3. Copy linux.env.example -> linux.env (untracked) and set GAME_DIR / PROTON_DIR / VODKA_RUNTIME_DIR
cp linux.env.example linux.env

# 4. Verify setup and launch (or open the source GTK4 launcher / install desktop entry)
./scripts/run-linux.sh --check
./scripts/run-linux.sh --4k --hdr
python3 launcher/vodka_launcher.py
./scripts/install-desktop.sh
```

> **One-time Linux OS tip (higher GPU clocks & better 1% / 0.1% lows):** Install `gamemode` + 32-bit `libgamemodeauto` (`sudo pacman -S --needed gamemode lib32-gamemode` on Arch; `gamemode gamemode.i686` on Fedora) and add your user to the `gamemode` group (`sudo usermod -aG gamemode "$USER"`, then re-login). `run-linux.sh` then lifts CPU scaling via `gamemoderun` and uses GameMode's `gpuclockctl` to hold your Radeon card at `power_dpm_force_performance_level=high` during the run, restoring `auto` on exit (set `LARP_GPU_PERF=0` to disable).

---

## PortWatch Lab Testing & Automated Benchmarking

[PortWatch Lab](https://portwatch-vi.xyz/lab/) tracks verified `3840x2160` FSR Quality (1440p internal → 4K), hardware ray tracing ON, frame generation OFF, texture thinning OFF, and 0-critical-error runs. RadeonVI includes a hands-free `/dev/uinput` Xbox 360 virtual controller harness (`scripts/auto-bench.py`), log verifier (`scripts/verify-log.sh`), and multi-run A/B comparator (`scripts/ab-bench.py`):

```bash
# Interactive PortWatch-compliant play (4K FSR Quality, HW-RT on, FG off, texture thinning off)
./scripts/run-linux.sh --portwatch        # add --sdr on SDR monitors

# Full PortWatch Lab evidence run (MangoHud per-frame CSV + 4K screenshots + conformance check; supports --hdr or --sdr)
VODKA_LAB_RECORD=1 python3 scripts/auto-bench.py --preset portwatch-rt --portwatch-evidence --evidence-minutes 5
VODKA_LAB_RECORD=1 python3 scripts/auto-bench.py --preset portwatch-rt --sdr --portwatch-evidence --evidence-minutes 5

# Quick PortWatch RT verification run without full 5-minute roam
python3 scripts/auto-bench.py --preset portwatch-rt --hdr

# Multi-run A/B experiment (does not pollute lab_runs.json)
VODKA_LAB_RECORD=0 python3 scripts/ab-bench.py run --label test --runs 3 --preset portwatch-rt
python3 scripts/ab-bench.py compare base test

# Check log health and PortWatch settings conformance
./scripts/verify-log.sh --portwatch /tmp/vodka_amd_play.log
```

You can also export sanitized PortWatch Lab ZIP bundles directly from the Launcher's **PortWatch Lab** tab.

### Verified Linux + AMD Baseline (`RX 6800 XT 16 GB`, `Ryzen 7 5700X`, `4K HDR10`, `GE-Proton 11`)
Detailed per-preset numbers live in [README-LINUX-AMD.md](README-LINUX-AMD.md). Highlights from earlier verified runs on this tree:

| Configuration | Output | Static Avg | 360° Spin Avg | Critical Errors | Untranslated Shaders |
| :--- | :---: | :---: | :---: | :---: | :---: |
| **PortWatch Lab RT** (`4K`, FSR Quality, HW-RT, FG Off) | **HDR10** | **35.4 FPS** (max 44.8) | **30.0 FPS** | **0** | **0** |
| **4K HDR10 FSR Balanced** (`FG Off`) | **HDR10** | **35.4 FPS** | **34.9 FPS** | **0** | **0** |
| **4K HDR10 FSR Balanced + FG 2x** (`FSR 3.1.6`) | **HDR10** | **~73.5 eff.** (`36.8 base`) | **~60.0 eff.** (`30.0 base`) | **0** | **0** |

**Wave 2 A/B result.** Three `portwatch-rt` runs on the RX 6800 XT averaged **38.29 FPS**, up **6.3%** from the `base-pw` average of **36.02 FPS**. All three reached the world with HDR10 active, frame generation off and zero critical errors. [Test method and frame pacing](README-LINUX-AMD.md#wave-2-ab-benchmark)

For in-depth architecture notes, troubleshooting, and tuning flags, see **[README-LINUX-AMD.md](README-LINUX-AMD.md)**.

---

## Support the Project

<div align="center">

[![Buy Me A Coffee](https://img.shields.io/badge/Buy%20Me%20A%20Coffee-Donate-yellow?style=for-the-badge&logo=buy-me-a-coffee)](https://www.buymeacoffee.com/andbal)
[![Ko-fi](https://img.shields.io/badge/Ko--fi-Support-red?style=for-the-badge&logo=ko-fi)](https://ko-fi.com/andbal)

</div>

---

## License & Credits

RadeonVI ([`Andbal23/RadeonVI`](https://github.com/Andbal23/RadeonVI)) is licensed under **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)**. See [LICENSE](LICENSE) and [GPLv3 §6](https://www.gnu.org/licenses/gpl-3.0.html#section6).

- **GPLv3 §5(a) modification notice:** Modified in 2026 from upstream [`skuza-oss/vodka`](https://github.com/skuza-oss/vodka) (`v0.7.0`) with Linux cross-compilation, dual `1M`/`2M` AMD replacement shaders, RDNA 2 native lowering & `FAST_F16`, unified single-`RayQuery` RADV optimizations, ReBAR `GPU_UPLOAD` FedHeap enabled by default through upstream's stripe-guarded `LARP_HEAP_DIRECT`, async LUT HDR10 capture, Wayland HDR10 integration, native GTK4 + Libadwaita launcher, and automated A/B verification tools.
- **GPLv3 §6 corresponding source:** Binary releases are always accompanied by the complete corresponding source code, build scripts, and replacement HLSL files in this repository.

### Upstream & Community Acknowledgements
- **[VODKA (`skuza-oss/vodka`)](https://github.com/skuza-oss/vodka)** — Direct upstream base compatibility layer, replacement HLSL foundation, `sendprep`, `heapfeed`, `warm-manifest-v1.bin`, `F10` overlay, and upscaler/FG framework.
- **[VIctory-xmem (`lobomfz/VIctory-xmem`)](https://github.com/lobomfz/VIctory-xmem)** — RDNA native float lowering, RADV driver insights (`radv_disable_dcc_stores`, `memory_allocator_skip_image_heap_clear`), and HWRT/memory architecture inspiration.
- **[LarpCity (`larpcity/larp`)](https://github.com/larpcity/larp)** & **[`iceboerg00/larp-amd`](https://github.com/iceboerg00/larp-amd)** — 2M descriptor heap layout (`heap-2097152`), Linux Proton/RADV research, and FSR override conventions.
- **Broader ecosystem:** **[VIctory](https://github.com/Marvisak/VIctory)** (Marvisak), **[XCL](https://github.com/ivall/xcl)** (ivall), **[CNF-larp by roystonfernz21](https://github.com/roystonfernz21/CNF-larp-GTA-6)**, **[Community Enhanced larp](https://github.com/gamingwithhomie/larp)**, **Darner**, **OceanDrive**, **GIMZZY**, **[VI-Ultrawide](https://github.com/outcome/VI-Ultrawide)** (outcome), **DropItLikeItsHot**, **MiniXS**, and **Boxon**.
