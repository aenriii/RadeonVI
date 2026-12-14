# RadeonVI (`vodka-linux-amd`) — Linux + AMD Technical Architecture

> **Repository:** [`https://github.com/Andbal23/RadeonVI`](https://github.com/Andbal23/RadeonVI) · **[Back to Overview](README.md)** · **[☕ Buy Me a Coffee](https://www.buymeacoffee.com/andbal)** · **[❤️ Ko-fi](https://ko-fi.com/andbal)**<br>
> **Built exclusively for Linux + AMD Radeon (Mesa RADV + GE-Proton + Native Wayland HDR10).** Fork of [`skuza-oss/vodka`](https://github.com/skuza-oss/vodka) (`v0.7.0`), licensed under **GPL-3.0-or-later**.  
> Supports HDR10, FSR upscaling and frame generation, a GTK4 desktop launcher and automated benchmarking. [Ultrawide setup, fork comparison and results](docs/ultrawide-amd.md)

---

## Texture detail and profiling

Try `scripts/run-linux.sh --resolution 3440x1440 --sdr --aniso 8` for more detail on oblique surfaces.
The choices are `off`, `2`, `4`, `8` and `16`. You can also set `LARP_ANISO_MIN=8` in linux.env.
Off keeps the original values. This sets a minimum for existing dynamic anisotropic samplers
with a mip range. It leaves stronger filters, comparison and reduction samplers, static samplers
and other effects unchanged. Higher filtering can increase GPU cost. Check `scripts/verify-log.sh`
for the first sampler that actually changed.

For A/B tests, `scripts/auto-bench.py --aniso 8` passes the override through to the engine.
The report includes memory activity, memory clock, GPU power, junction and memory temperatures
when the AMD driver exposes those counters. All are device-wide.
For local diagnostics without a working MangoHud log, set `LARP_LOG_PRESENT_US=1` and
`LARP_LOG=info`. The engine reports consecutive Present intervals in microseconds in each
completed reporting window. These are CPU-side timings at Present return, exclude generated
frames and do not replace the MangoHud CSV required for PortWatch evidence.
See the [RX 6800 XT results and log analysis commands](docs/ultrawide-rdna2-073.md) for a 3440×1440 comparison.

## Linux and AMD support

RadeonVI uses Mesa RADV and vkd3d-proton for Direct3D 12 on Linux. The build produces replacement shaders for both supported descriptor heap sizes. Runtime options include FSR, HDR10 on compatible Wayland displays and an optional performance overlay.

See the [comparison and test notes](docs/ultrawide-amd.md) for the upstream projects, tested configurations and measurement limits.

---

## Nix and NixOS

The flake builds `vodka.exe` and both replacement shader packs from source. It uses clang-cl, lld-link, dxc and the MSVC CRT and Windows SDK from nixpkgs (`windows.sdk`). The package also includes two pinned runtimes:

- Microsoft's `d3dcompiler_47.dll`, from the same SDK cabinet and with the same SHA-256s as `linux/setup.sh --install-compiler`. Without it, host ray tracing turns off.
- The AMD FidelityFX SDK 2.4.0 DLLs as `fsr/`, the files `get-runtimes-linux.sh` fetches.

The flake accepts [Microsoft's license terms](https://visualstudio.microsoft.com/license-terms/mt644918/) for the SDK, the same terms `cargo-xwin` accepts in `linux/build.sh`. It also accepts the Windows SDK license terms for `d3dcompiler_47.dll`. Review both before building. To leave the runtimes out, override the package with `withD3DCompiler = false` or `withFidelityFX = false`, or set the module options `d3dcompiler.enable` and `fidelityfx.enable`.

```bash
nix run github:Andbal23/RadeonVI            # the GTK4 launcher
nix run github:Andbal23/RadeonVI#run -- --check
nix build github:Andbal23/RadeonVI#radeonvi-engine   # vodka.exe + shader-replace/ only
```

The package installs `radeonvi` (`scripts/run-linux.sh`), `radeonvi-launcher`, `radeonvi-get-runtimes`, `radeonvi-bench`, `radeonvi-verify-log` and `radeonvi-portwatch` (`scripts/portwatch_log.py`), plus a desktop entry. It bundles MangoHud for `--hud`, `--record` and the bench's frame logs. The store is read-only, so settings go in `~/.config/vodka-linux-amd/linux.env`. Runtimes you add (`fsr/`, `xess/`, `SDL3.dll`, `d3dcompiler_47.dll`) go in `VODKA_RUNTIME_DIR`, which defaults to `~/.local/share/vodka-linux-amd/runtime`. They take precedence over the packaged ones.

Proton is found in the usual Steam folders and in `STEAM_EXTRA_COMPAT_TOOLS_PATHS`. That covers GE-Proton installed through `programs.steam.extraCompatPackages = [ pkgs.proton-ge-bin ]`. GameMode's `gpuclockctl` is found beside `gamemoderun`, so the card's top power state also works on NixOS for members of the `gamemode` group. When the user can write `power_dpm_force_performance_level` directly, as `gpuPerf.enable` sets up, the launch needs neither GameMode nor pkexec.

The launch runs GE-Proton's Wine directly, outside Steam. Wine starts 32-bit helpers from Proton's `i386-unix` on every launch, and NixOS has no 32-bit loader outside an FHS runtime. The NixOS module therefore runs Wine inside `steam-run` (`wineWrapper`, unfree like Steam; set `LARP_WINE_WRAPPER` for the same elsewhere), and also turns on `programs.nix-ld`. `radeonvi --check` warns when neither a wrapper nor `/lib/ld-linux.so.2` is there. The module:

```nix
{
  inputs.radeonvi.url = "github:Andbal23/RadeonVI";
  # in a NixOS configuration:
  imports = [ inputs.radeonvi.nixosModules.default ];
  programs.radeonvi = {
    enable = true;          # package, nix-ld and GameMode
    # d3dcompiler.enable = false;  # leave out d3dcompiler_47.dll
    # fidelityfx.enable = false;   # leave out the FSR DLLs
    gpuPerf.enable = true;  # optional: lets the "video" group hold the card's top power state, no pkexec needed
    proton.package = pkgs.proton-ge-bin;  # optional: launch with this Proton (GE-Proton 11-16 or later)
    environment.LARP_HDR = "0";  # optional: launch defaults; the environment and linux.env still win
    ntsync.enable = true;   # optional: ntsync module and /dev/ntsync access
  };
}
```

With Home Manager, `homeManagerModules.default` installs the package and can manage `linux.env`. A managed file is read-only, so the launcher's Save Paths no longer changes it:

```nix
programs.radeonvi = {
  enable = true;
  settings = { GAME_DIR = "/games/title"; LARP_RESOLUTION = "3440x1440"; LARP_HDR = true; };
};
```

---

## Verified Live Benchmarks (Linux + AMD)

Measured hands-free via `scripts/auto-bench.py` (static baseline + 20 s 360° camera spin, **live `LARP_PERF_OVERLAY=1` HUD**, **0 critical errors**, **0 untranslated shaders**, **0 quad-mask missing**):

- **Test System:** AMD Ryzen 7 5700X (8C/16T) · Radeon RX 6800 / 6800 XT (16 GB VRAM, ReBAR ON) · 32 GB RAM · Arch Linux (Wayland, `GE-Proton11-17`, Mesa RADV, `--card-budget 13808`)

| Preset / Configuration | Display | Static Avg FPS | 360° Spin Avg FPS | 1% Low (Spin) | 0.1% Low (Spin) | Critical Errors |
| :--- | :---: | :---: | :---: | :---: | :---: | :---: |
| **PortWatch Lab RT** (`4K`, FSR Quality 67%, HW-RT, FG Off) | **HDR10** | **35.43 FPS** (max 44.8) | **30.00 FPS** | **20.88 FPS** | **20.88 FPS** (`47.9 ms` worst) | **0** |
| **4K HDR10 FSR Balanced** (FG Off, `LARP_HEAP_GAP=4096`) | **HDR10** | **35.40 FPS** (max 39.3) | **34.88 FPS** | **22.03 FPS** | **19.08 FPS** (`52.4 ms` worst) | **0** |
| **4K HDR10 FSR Performance** (FG Off) | **HDR10** | **36.20 FPS** (max 40.9) | **37.20 FPS** | **23.15 FPS** | **21.98 FPS** (`45.5 ms` worst) | **0** |
| **1440p HDR10 FSR Quality** (FG Off) | **HDR10** | **37.45 FPS** (max 42.9) | **36.98 FPS** | **23.75 FPS** | **22.22 FPS** (`45.0 ms` worst) | **0** |
| **4K SDR FSR Balanced** (FG Off, `--capture-screenshots`) | **SDR** | **38.27 FPS** (max 44.7) | **32.75 FPS** | **22.03 FPS** | **12.33 FPS** | **0** |
| **4K HDR10 FSR Balanced + FSR 3.1.6 FG (2x)** | **HDR10** | **36.77 base** (~73.5 disp) | **30.00 base** (~60.0 disp) | **21.46 base** | **17.27 base** | **0** |
| *Reference: MiniXS v2.1.1 (same PC, PortWatch RT)* | *SDR* | *32.41 avg overall* | *38.53 ms avg* | *—* | *1.0 min FPS* | *10 error lines* |

### Wave 2 A/B Benchmark

RX 6800 XT 16 GiB, `portwatch-rt` at 3840×2160 HDR10, FSR 3.1.6 Quality, hardware RT and frame generation off. Each configuration ran three times with 25 seconds stationary and 25 seconds of camera rotation. Values are mean ± standard deviation across runs.

| Configuration | Average FPS | 1% low proxy | 0.1% low proxy | Critical errors |
| :--- | ---: | ---: | ---: | ---: |
| `base-pw` | 36.02 ± 1.08 | 4.42 ± 5.24 | 1.34 ± 0.04 | 0 |
| Wave 2 (`100cfb4`) | 38.29 ± 0.77 | 18.33 ± 2.58 | 5.72 ± 1.73 | 0 |
| Wave 2 with `LARP_SUBRENDER_WORKERS=5` | 38.94 ± 1.07 | 11.52 ± 2.75 | 6.51 ± 1.22 | 0 |

The legacy harness estimates the lows from the slowest reported p99 and the maximum present interval across five-second windows. Per-frame MangoHud telemetry provides the frame distribution for evidence runs.

The five-worker profile recorded up to 2.88 ms of compute queue work per frame. The average FPS difference was within run-to-run variance and the 1% low proxy fell, so normal launches retain the default worker count.

A separate Wave 2 evidence run recorded **2,729 MangoHud frames over 70.28 seconds in-world**, with **38.81 avg FPS**, **18.92 FPS 1% low**, and **7.12 FPS 0.1% low**. One-second GPU-wide samples peaked at **13.35 GiB VRAM** and **0.86 GiB GTT**. The build used direct ReBAR uploads, produced two 4K screenshots with the FPS overlay, and logged zero critical errors and zero untranslated shaders.

Single-run tuning checks kept the existing defaults. `RADV_EXPERIMENTAL=transfer_queue`, `radv_disable_dcc_stores=false`, and `no_staggered_submit` recorded 39.01, 39.68, and 39.05 avg FPS respectively, with lower 0.1% low estimates than Wave 2. `LARP_OPT_FEED_UNLOCKED=1` recorded 37.24 avg FPS and increased mean CPU preparation time from 4.09 to 10.46 ms.

Further checks on 2026-12-14 (RX 6800 XT, Ryzen 7 5700X, kernel 7.3 zen, 1440p to 4K FSR Quality, hardware ray tracing, no frame generation, card held at `high`) also kept the defaults. The test save loads in one of three load states (about 2300, 3400 or 5300 draws a frame), so only runs in the same state are compared. At about 5300 draws the default ran at 25.1 avg FPS; `WINENTSYNC=1` at 25.2 and 24.6; the sched_ext schedulers `scx_lavd --performance` at 25.1 and 24.9 and `scx_bpfland` at 24.9. At about 2300 draws the default ran at 31.3; `WINENTSYNC=1` at 29.4 and 29.6; `scx_bpfland` at 30.3. Proton-CachyOS 11.0-20261203 (nightly) matched GE-Proton11-18, which carries the same vkd3d-proton; Proton Experimental and Proton-CachyOS 11.0-20260601 did not start the title. No scheduler, sync mode or other Proton build is recommended over the defaults.

---

## RDNA 2 graphics and performance changes

1. **Zero Dropped Compute Shaders on Wave64 (`crates/larp-shader/src/emit/lower.rs`):**  
   Ported partial-wave fp16 `half_sum()` using `waveActiveBallot` + `unaryBits.i32` (`firstbitlo`), fixing two compute shaders (`b22a16a178976e1b`, `a26a38d61f256901`) that previously dropped 14–41 dispatches per frame.
2. **Exact Quad-Sample Masking for Replaced Pixel Shaders (`crates/larp-gpu/src/pipeline.rs`):**  
   Replaced G-buffer pixel shaders (`43e24028d4a1faef`, `43fc2af1f70920f1`) now compile translated quad-mask variants on demand whenever a draw uses a quad sample mask—restoring exact Series X alpha-dither/stipple foliage fades while keeping fast HLSL replacements for all unmasked draws.
3. **104 AMD 2M-Heap Shader Replacements (`crates/larp-gpu/src/shader_replace.rs`):**  
   Compiles dual `1M` and `2M` (`heap-2097152`, `-DLARP_RDNA_WAVE64=1`) DXIL packs via native Linux `dxc`, unlocks safe NVIDIA-retired graphics shaders plus foliage G-buffer pixel shaders (`6539386abadf88c7`, `64ea0f3428db6a24` — visually verified at 4K) on AMD, and keeps ped face/hair shaders (`2d0cace65bc05bb2`, `f841ad74ec6e7367`, `5bd95fdec765c0d6`) on bit-exact translation.
4. **Startup FSR / XeSS Negative Mip-Bias (`crates/larp-gpu/src/dlss.rs`, `mip_bias.rs`):**  
   Seeds `LARP_MIP_BIAS=auto-soft` from `settings.ini` before the game creates its startup samplers (`-0.788` at Balanced, `-0.585` at Quality), eliminating blurry upscaled textures.
5. **Linux OS Stack & RDNA 2 Frame-Pacing (`scripts/run-linux.sh`):**  
   - Launches via `gamemoderun` + `ionice -c 2 -n 0` for maximum DirectStorage I/O & scheduler priority (tip: `sudo usermod -aG gamemode $USER` lets GameMode lift `powersave` CPU governors to `performance` for tighter 1% / 0.1% lows).
   - Holds the Radeon card at its top power state for the run (`power_dpm_force_performance_level=high`, back to `auto` when the game ends) through GameMode's helper, for members of the `gamemode` group. With the driver default the clock follows the load and settles low under a frame-paced game: on an RX 6800 XT the same scene ran at 20-26 FPS on `auto` and a steady 28 FPS on `high`, with higher 1% lows. It draws more power; `LARP_GPU_PERF=0` turns it off.
   - Disables `RADV_EXPERIMENTAL=transfer_queue` and sets `LARP_HEAP_GAP=4096` (cutting copy-queue stalls and boosting 4K static FPS by `+8%`).
   - Enables `LARP_OPT_RELEASE_HELD=1` (async D3D12 resource reaper), `LARP_PRELOAD_NO_DEPTH=drawn`, and auto-calculates `--card-budget` VRAM headroom (`vram_mb - clamp(vram_mb / 10, 1024, 2048)` on T1/T2, or `min(system, MemTotal + carve - 12288)` with a `6144` MiB floor on T3 APUs).
   - Skips Windows-only NVIDIA `DXCache` `VirtualQuery` working-set walks on non-NVIDIA GPUs (`crates/larp-gpu/src/drivercache.rs`).
6. **Native Wayland HDR10, HDR10 Screenshots & Fixed FSR 3.1.6 FG:**  
   Launches directly via `winewayland.drv` + `VkLayer_GE_hdr_colorspace` + `DXVK_HDR=1` (`DXGI_COLOR_SPACE_RGB_FULL_G2084_NONE_P2020`), includes ST.2084 PQ-tonemapped 4K HDR10 PNG capture in `crates/larp-gpu/src/capture.rs` (`--capture-screenshots`, `has_4k_evidence: true` in PortWatch Lab bundles), and feeds true simulation `title.frame_ms` + `meters` fallback (`1.0`) into `fsrfg::Prepare` to eliminate FG disocclusion shimmer.

### Linux Defaults and Diagnostic Switches (`RadeonVI v0.7.6`)

`scripts/run-linux.sh` sources `scripts/lib/hwdetect.sh` and `scripts/lib/fsr4.sh` and sets each value below only when the variable is not already set (`${VAR:-tier}`). Override one with `VAR=value ./scripts/run-linux.sh ...`.

#### Hardware Tiers (`scripts/lib/hwdetect.sh`)

`hwdetect.sh` picks the AMD GPU with the largest VRAM (preferring dGPUs, override with `LARP_GPU_PCI`, exports `MESA_VK_DEVICE_SELECT=1002:<did>`), reads GC `major.minor.revision` from `ip_discovery` (override with `LARP_GPU_GC`), detects APUs (including `0x164e` Raphael iGPU, which is never treated as RDNA2 dGPU), ReBAR, RAM, Mesa, OS/Flatpak/gamescope, and assigns a tier (`LARP_HW_TIER=t1|t2|t3`):

- **T1:** dGPU with `>= 15360 MiB` VRAM and `>= 24 GiB` RAM
- **T2:** smaller dGPU or `16 GiB` RAM
- **T3:** APU (or handheld)

| Setting | T1 | T2 | T3 |
| :--- | :--- | :--- | :--- |
| `--card-budget` | `vram - clamp(vram/10, 1024, 2048)` | same formula | `min(system, MemTotal + carve - 12288)`, floor `6144` |
| `LARP_STREAM_THIN` | `off` | `pool` | `on` |
| `LARP_KEPT_MIPS_MB` | unset (Rust `512`) | `256` | `128` |
| `LARP_ALIAS_SHARE` | unset | `1` | `1` |
| `LARP_TEX_BLOCK_MB` | unset (`64`) | `32` | `32` |
| `LARP_WINDOW_MAPPED_MB` | unset | `1024` | `512` |
| `LARP_DSTORAGE_WORKERS` | `10` if `nproc >= 16` and `RAM >= 31 GiB`, else unset | unset | `4` |
| `LARP_IN_WORLD_PIPELINE_WORKERS` | unset | unset | `1` |
| `LARP_RT_FAST_TRACE` | `all` on RDNA2, `top` on RDNA3/4 | `top` | `top` |
| `radv_disable_dcc_stores` | `true` on RDNA2 | `true` | unset |
| Resolution default | `3840x2160` (`--4k` forces 4K) | `2560x1440` | `1920x1080` (`1280x800` handheld) |
| `MESA_SHADER_CACHE_MAX_SIZE` | `32G` | `32G` | `16G` |
| `LARP_DSTORAGE_CACHE_GB` | `min(64, free/4)` | `min(64, free/4)` | `min(64, free/4)` |

On RDNA2 dGPUs (`gc 10.3.*`), `hwdetect.sh` also enables `LARP_RT_COPY_SRV=1` and (on Mesa `>= 26.3`) `LARP_BARRIER_PFP_SYNC=1`.

#### FSR 4 Contract & Provisioning (`scripts/lib/fsr4.sh`)

- `LARP_FSR4=off|auto|int8|int8_lite|int8_rdna2|fp8` (default `auto`: `fp8` on RDNA4, `int8` on RDNA3 dGPU, `off` on APUs, RDNA2, and non-AMD; `fp8` on non-RDNA4 requires `LARP_FSR4_FORCE=1`).
- `LARP_FSR4_PROVIDER=sdk|driver` (default `sdk`; `fp8`, `int8_lite`, and `int8_rdna2` force `driver`).
  - **SDK (`amdxc64=d`):** sets `LARP_FSR_VERSION=4` using the FidelityFX SDK 2.4.0 DLLs fetched by `./scripts/get-runtimes-linux.sh` (GPUOpen `7539ae8b`, SHA-256 verified).
  - **Driver (`amdxc64=b`):** sets `FSR4_UPGRADE=1`, `FSR4_MODEL=<mode>` (unset for `fp8`), `MLFG_UPGRADE=0`, and `wmma_rdna3_workaround` in `DXIL_SPIRV_CONFIG` on RDNA3/3.5. Requires a Proton `amdxc64.dll` with `UpdateFfxApiProviderEx` + `int8_rdna2` and provisions `amdxcffx64.dll` via `python3 -I scripts/fsr4-provision.py` (protonfixes manifest on `loathingkernel.github.io`, MD5 + pinned SHA-256 `4.1.1`). Falls back to `sdk` `int8` on failure.
- Frame Generation always stays on `LARP_FSR_FG_VERSION=3.1`. `FSR_WATERMARK` and `FSR_FG_WATERMARK` are always unset.
- RadeonVI never commits or bundles proprietary AMD binaries; run `./scripts/get-runtimes-linux.sh` or `scripts/fsr4-provision.py` locally.

| Variable | Linux default | Effect |
| :--- | :--- | :--- |
| `LARP_HEAP_DIRECT` | `1` | Keeps the fed graphics heap in ReBAR `GPU_UPLOAD` memory and writes it in place. Upstream's per-stripe guard falls back to a queued copy while a submission in flight still reads the stripe (LarpCity #5707). `scripts/verify-log.sh` prints the `% in place` figure. `0` uses the copy queue. The old `LARP_FED_REBAR=0` still maps to `0`. |
| `LARP_PRELOAD_NO_DEPTH` | `drawn` | Preloads pipelines drawn in earlier runs, plus bake and cull pipelines, at startup. `auto` also preloads shadow casters (more RAM, longer startup). `off` disables the preload. The old `LARP_KEEP_DRAWN_PIPELINES=0` maps to `off`. |
| `LARP_STREAM_THIN` | `off` | Streaming-pressure texture thinning (LarpCity #5691) drops far and middle streamed textures below the title's mip choice while the card is past its memory target. `off` keeps the title's choice, which preserves 4K parity. `pool` thins only on pool refusal storms. `on` is upstream's behaviour. |
| `LARP_HITCH_MS` | `65` | Logs frames longer than this many milliseconds by category, including pipeline waits. Use it to find what causes 0.1% lows. |
| `LARP_QUEUE_TIMES` | unset | `1` reports CPU wall times of queue calls without GPU timestamps. Translation is included in ExecuteCommandLists. Full card timing takes precedence. |
| `LARP_GPU_PERF` | `auto` | Holds the AMD GPU at `power_dpm_force_performance_level=high` during the run (back to `auto` on exit) via GameMode's `gpuclockctl` for `gamemode` group members. Set `0` or `off` to leave the driver default (`auto`). |
| `LARP_SUBMIT_AHEAD` | unset (opt-in) | `1` offloads the title's queue submissions and `ExecuteCommandLists` onto a dedicated `larp-submit-ahead` thread. Leave off by default; useful for opt-in CPU-bound trials. |
| `LARP_KEEP_GRAPHICS_PIPELINES` | unset | `base` keeps graphics pipelines resident after startup. `all` (or `1`) also keeps quad variants. Both stop at a 4 GiB memory floor. |
| `LARP_PIPELINE_BANNER` | unset | `off` hides the pipeline-compilation banner. `startup` shows it only while startup compilation runs. |
| `LARP_OBJECT_DIRECT`, `LARP_GPU_DETILE`, `LARP_COMPACT_TEXTURES` | upstream defaults | Candidates for A/B runs only. None is a Linux default until measured. |

Leave these at their defaults on Linux: frame warp (NVIDIA only), `LARP_DLSS_KEEP_SR` and `LARP_RR_PREWARM_SR` (DLSS only), and `LARP_ALIAS_TILED` (upstream disables it on AMD and Wine).

---

## Prerequisites (Linux)

- **GPU & Driver:** AMD RDNA 2 / RDNA 3 / RDNA 4 (RX 6000 / 7000 / 9000; 16 GB VRAM recommended for 4K) with Mesa RADV (`vulkan-radeon`) and Resizable BAR enabled.
- **Proton:** `GE-Proton 11+` (includes `winewayland.drv` and `VkLayer_GE_hdr_colorspace` for HDR10). A stock GE-Proton release works as is. `scripts/run-linux.sh` uses its bundled vkd3d-proton and DXVK. Without `PROTON_DIR`, the script selects the newest GE-Proton by version.
- **Native `d3dcompiler_47.dll` in the prefix** (for hardware ray tracing): see [Troubleshooting](#troubleshooting).
- **Build Tools:** `rustup` (`x86_64-pc-windows-msvc` target), `clang`, `lld`, `llvm`, Linux `dxc` (`tools/dxc/bin/dxc`), and an MSVC/Windows SDK sysroot (`MSVC_SDK`).
- **Launcher:** Python 3 with `python-gobject`, `gtk4`, `libadwaita` (standard on GNOME / Arch / Fedora / Ubuntu).

---

## Quick Start

### 1. Build `vodka.exe` & 1M/2M Replacement Shaders
```bash
./scripts/build-linux.sh
```

### 2. Configure Local Paths (`linux.env`, untracked in git)
Copy [`linux.env.example`](linux.env.example) to `linux.env` in the repository root, then edit it (or use the GUI Launcher's **Setup** tab):
```bash
cp linux.env.example linux.env
# GAME_DIR="/path/to/your/game"
# VODKA_RUNTIME_DIR="/path/to/vodka-runtime"   # contains fsr/, xess/, SDL3.dll
# PROTON_DIR and VKD3D_DLL_DIR are optional (default: newest GE-Proton and its own vkd3d-proton)
```
Then check the setup. This command launches nothing and changes nothing:
```bash
./scripts/run-linux.sh --check
```
It reports the Proton name and version, whether the prefix is initialised, and whether the prefix's `d3d12.dll` and `d3d12core.dll` are vkd3d-proton or Wine's builtin. It also reports `dxgi.dll` (DXVK), native vs builtin `d3dcompiler_47`, the active display mode (with a `--sdr` reminder under Wayland), hardware tier, FSR 4 mode, `LARP_GPU_PERF` eligibility, ReBAR, the Mesa version, `ntsync`, and the 3 FidelityFX SDK DLLs in `fsr/`. At each launch, the script copies the selected vkd3d-proton (`d3d12`, `d3d12core`), Proton's DXVK `dxgi`, and any native `d3dcompiler_47.dll` in `$VODKA_RUNTIME_DIR` into the prefix's `system32` when they differ. It always sets `d3d12=n;d3d12core=n`.

### 3. Launch the Native GTK4 + Libadwaita Desktop Launcher
```bash
python3 launcher/vodka_launcher.py
```
Install an application menu shortcut (`~/.local/share/applications/vodka-linux-amd.desktop`):
```bash
./scripts/install-desktop.sh
```
The English launcher has five tabs.

- **Play** shows the selected output and estimated FSR render size, HDR, readiness checks, benchmarks and save backups. Play uses the displayed choice immediately. Save display remembers it.
- **Log** shows the current log and runs the health check.
- **Graphics** edits FSR, XeSS, sharpening, FPS cap, frame generation, mip bias and AMD options. Save after selecting a preset.
- **PortWatch Lab** keeps run history and exports sanitized bundles. The standard evidence profile still requires 3840×2160.
- **Setup** selects game, runtime, Proton, driver and data paths. It also builds the engine and installs the desktop entry.

### 4. CLI Usage & Automated Benchmarking
```bash
# Use one of the outputs listed in scripts/lib/resolutions.txt
./scripts/run-linux.sh --resolution 5120x1440 --sdr
python3 scripts/auto-bench.py --resolution 3440x1440 --sdr --mode quality --fg off

# Play PortWatch-compliant 4K FSR Quality (1440p->4K), HW-RT on, FG and texture thinning off
./scripts/run-linux.sh --portwatch        # add --sdr on Wayland SDR monitors
# The same 4K run on a smaller monitor: a nested gamescope renders 3840x2160
# and scales it to the display (SDR; LARP_GAMESCOPE_OUTPUT=WxH sets the window)
./scripts/run-linux.sh --portwatch --gamescope
python3 scripts/auto-bench.py --preset portwatch-rt --gamescope

# A report at https://portwatch-vi.xyz/lab/#report from your own play:
# --record keeps a per-frame MangoHud log from the start (or use --hud and
# Shift_L+F2 to start and stop one in the world), in ~/.cache/vodka-linux-amd/mangohud-logs/
./scripts/run-linux.sh --portwatch --gamescope --record
# Then every number the form asks for, in its order, and portwatch-frames.csv
# for its frame-time log (--skip-secs drops loading and menus)
python3 scripts/portwatch_log.py form "$(ls -t ~/.cache/vodka-linux-amd/mangohud-logs/*[0-9].csv | head -1)" --skip-secs 60
# (radeonvi-portwatch form ... from the Nix package)

# Play 4K HDR10 (Wayland defaults to HDR10; pass --sdr on SDR monitors or set LARP_HDR=0 in linux.env)
./scripts/run-linux.sh --4k --hdr
./scripts/run-linux.sh --4k --sdr

# Play 4K HDR10 with MangoHud overlay (config/mangohud.conf; Shift_R+F12 toggles MangoHud, F9 toggles in-engine HUD)
./scripts/run-linux.sh --4k --hdr --hud

# Play 1440p SDR
./scripts/run-linux.sh --1440p --sdr

# Readiness report (Proton, prefix, vkd3d-proton, d3dcompiler_47, GPU, FSR 4); launches nothing
./scripts/run-linux.sh --check

# One-line machine-parseable hardware/tier/FSR4 summary; launches nothing
./scripts/run-linux.sh --detect

# Print the environment and command line a launch would use; launches nothing
./scripts/run-linux.sh --print-env

# Fetch and SHA-256 verify FidelityFX SDK 2.4.0 DLLs into $VODKA_RUNTIME_DIR/fsr
./scripts/get-runtimes-linux.sh

# Verify latest log health (0 errors, HDR10, Mip Bias, untranslated shaders)
./scripts/verify-log.sh /tmp/vodka_amd_play.log

# Automated hands-free 360° spin benchmark (with live FPS/1%/0.1% overlay)
python3 scripts/auto-bench.py --preset portwatch-rt --hdr

# In-world per-frame MangoHud log and 4K screenshots for the Labs ZIP exporter (supports --hdr or --sdr)
VODKA_LAB_RECORD=1 python3 scripts/auto-bench.py --preset portwatch-rt --portwatch-evidence --evidence-minutes 5
VODKA_LAB_RECORD=1 python3 scripts/auto-bench.py --preset portwatch-rt --sdr --portwatch-evidence --evidence-minutes 5

# Multi-run A/B benchmark harness (mean ± sd + noise test, opt-out of lab_runs.json)
python3 scripts/ab-bench.py run --label base --runs 3 --preset portwatch-rt
```

### In-Game Hotkeys
- **`F9`**: Cycle on-screen Performance HUD (Off → Simple → Full with FPS, 1% / 0.1% Lows, frametime graph, VRAM).
- **`F10`**: Open in-game Settings Menu (live upscaler, sharpening, frame generation, FPS cap).

---

## Troubleshooting

- **First launch takes several minutes:** Initial shader translation + pipeline compilation builds `~/.cache/vodka-linux-amd/{shaders,pipelines}`. Subsequent launches start in ~12 seconds.
- **Black screen before the main menu:** Keep `LARP_SKIP_INTRO=off` (the default). Skipping the boot movies can leave the title waiting before the menu opens.
- **Wayland SDR monitors & HDR10:** Under Wayland, `scripts/run-linux.sh` defaults to HDR10 (`LARP_HDR=1` + `WAYLANDDRV_FORCE_HDR=1`). On SDR monitors under Wayland, pass `--sdr` (or set `LARP_HDR=0` in `linux.env`) to avoid washed-out or over-bright output. For HDR10, ensure HDR is enabled in GNOME/KDE Display Settings and `GE-Proton 11+` (`winewayland.drv` + `hdr-colorspace`).
- **`host device: no D3D12 device ... error=0x80004002`, `DxgiAdapter::QueryInterface: Unknown interface query 17399d75-964e-4c03-99f8-9d4fd196dd62`, then `copies back: ... WaterTarget ...; stopping` (exit code 9 or 53):** Wine's builtin `d3d12.dll` (upstream vkd3d) was loaded instead of vkd3d-proton. It asks DXVK's `dxgi` for a Wine-only interface and gets `E_NOINTERFACE`. Without a host device, nothing renders and FSR, XeSS and ray tracing all turn off. Older `run-linux.sh` versions caused this when `VKD3D_DLL_DIR` was unset: they ran Proton's `wine` directly and skipped the `proton` script, so the `d3d12=n;d3d12core=n` overrides were never set. The script now always sets those overrides and copies the selected vkd3d-proton into the prefix. A stock GE-Proton release works without `VKD3D_DLL_DIR`. VODKA now stops at startup with **exit code 112** and names the cause. If you see this message:
  - run `./scripts/run-linux.sh --check`. Both `prefix d3d12.dll` and `prefix d3d12core.dll` should be vkd3d-proton. `Wine builtin` means the launch will replace them.
  - if you set `WINEDLLOVERRIDES` yourself, it must contain `d3d12=n;d3d12core=n`. The script warns when it does not.
  - a `d3d12.dll` or `dxgi.dll` beside `vodka.exe` loads before the prefix's copy. `--check` lists it.
  - `LARP_ALLOW_NO_HOST_DEVICE=1` keeps the old behaviour of running on without a device and drawing nothing. It exists only for tests and offline tools.
- **`host ray tracing: a pass of ours does not compile` (ray tracing off), or `--check` reports that `d3dcompiler_47` is Wine's builtin:** VODKA compiles its own compute passes at run time with `D3DCompile`. Wine's builtin `d3dcompiler_47` (vkd3d-shader in GE-Proton11-17) rejects the original position-pool copy pass with `E5005: Method 'Load4' is not defined on type 'RWByteAddressBuffer'`. On RDNA 2 dGPUs, `hwdetect.sh` enables `LARP_RT_COPY_SRV=1` by default so host ray tracing stays on even with Wine's builtin; on other GPUs, host ray tracing turns off unless a native 64-bit Microsoft `d3dcompiler_47.dll` is present. Place a native `d3dcompiler_47.dll` in `$VODKA_RUNTIME_DIR` (recommended — `scripts/run-linux.sh` auto-syncs it into the prefix's `drive_c/windows/system32` on launch, including fresh prefixes), beside `vodka.exe`, or directly inside `drive_c/windows/system32` (default prefix: `~/.local/share/vodka-linux-amd/proton_compat/pfx`). The script loads it native-first (`d3dcompiler_47=n,b`). Legal sources:
  - the Windows SDK, which installs it as a redistributable under `Redist/D3D/x64/d3dcompiler_47.dll`;
  - `winetricks`, which downloads Microsoft's redistributable package: `WINEPREFIX=<prefix> WINE="$PROTON_DIR/files/bin/wine" WINESERVER="$PROTON_DIR/files/bin/wineserver" winetricks -q d3dcompiler_47`;
  - the copy in `C:\Windows\System32` of a Windows 10/11 installation you are licensed for.

  Never commit the DLL. This repository ships no Microsoft binaries.
- **Never set `RADV_DEBUG=nosmemmitigation`:** VODKA uses `VK_BUFFER_CREATE_SPARSE_RESIDENCY_BIT` reserved buffers; disabling RADV's null-PRT SMEM mitigation will trigger `0x887A0005` GPU resets.

---

## License & Credits

This fork ([`Andbal23/RadeonVI`](https://github.com/Andbal23/RadeonVI)) is licensed under **GNU General Public License v3.0 or later (`GPL-3.0-or-later`)**. See [LICENSE](LICENSE).

- **GPLv3 §5(a) modification notice:** This Linux + AMD edition modifies upstream [`skuza-oss/vodka`](https://github.com/skuza-oss/vodka) (`v0.7.0`, modified 2026) with dual-heap (`1M`/`2M`) replacement HLSL compilation, RDNA 2 native float lowering and RADV-safe shader optimization, native Wayland HDR10 and PQ-tonemapped capture, Linux cross-compilation and launch scripts, a GTK4 + Libadwaita launcher with sanitized PortWatch Labs bundle export, and automated `/dev/uinput` benchmarking.
- **GPLv3 §6 corresponding source:** Any binary distribution of this fork must be accompanied by equivalent access to the complete corresponding source code for that exact build, including build scripts, replacement HLSL sources, and launcher sources.
- **No game files:** This repository contains no original game files, executables, assets, saves, or proprietary SDK binaries.

### Upstream & Reference Credits

- **VODKA ([`skuza-oss/vodka`](https://github.com/skuza-oss/vodka), GPL-3.0-or-later):** Base compatibility layer, replacement HLSLs, `sendprep`, `heapfeed`, `warm-manifest-v1.bin`, `F10` overlay, and XeSS/FSR/DLSS integration.
- **VIctory-xmem ([`lobomfz/VIctory-xmem`](https://github.com/lobomfz/VIctory-xmem), GPL-3.0):** RDNA native float lowering (`max_min`, `med3`, `fract`, `trig_turns`), `nir_normalize_sin_cos` RADV insight, `memory_allocator_skip_image_heap_clear`, and `radv_disable_dcc_stores=true`.
- **LarpCity ([`larpcity/larp`](https://github.com/larpcity/larp), GPL-3.0-or-later) & [`iceboerg00/larp-amd`](https://github.com/iceboerg00/larp-amd):** 2M descriptor heap layout (`heap-2097152`), Linux Proton/RADV tuning, and `LARP_FSR_VERSION` / `LARP_FSR_FG_VERSION` naming.

See the [upstream and community acknowledgements](README.md#upstream--community-acknowledgements) for additional contributors.
