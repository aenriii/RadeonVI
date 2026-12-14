#!/usr/bin/env bash
set -euo pipefail

root="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"

usage() {
    cat <<'EOF'
Usage: scripts/run-linux.sh [options] [-- extra vodka.exe args]

  --resolution WxH    output size or auto, e.g. 3440x1440 or 5120x1440 (see scripts/lib/resolutions.txt)
  --aniso N           minimum anisotropic filtering for eligible textures (off, 2, 4, 8, 16)
  --4k | --1440p      shortcuts for 3840x2160 or 2560x1440
  --portwatch         4K FSR Quality (1440p->4K), HW-RT on, frame generation and texture thinning off
  --hdr | --sdr       Wayland HDR10 on/off (default: on under Wayland)
  --gamescope         run inside a nested gamescope that renders at the game's
                      resolution and scales it to the display (LARP_GAMESCOPE=1),
                      e.g. --portwatch --gamescope for 4K on a smaller monitor
  --hud               MangoHud overlay (Shift_R+F12 toggles MangoHud; F9 toggles in-engine overlay);
                      Shift_L+F2 starts and stops a per-frame log in the cache's mangohud-logs/
  --record            --hud with that log running from the start (PortWatch Lab reports:
                      then portwatch_log.py form LOG.csv)
  --card-times        LARP_CARD_TIMES=1 (GPU zone timings)
  --log PATH          log file (default /tmp/vodka_amd_play.log)
  --check             readiness report (Proton, prefix, vkd3d-proton, GPU, FSR 4); does not launch
  --detect            one-line machine-parseable hardware/tier/FSR4 summary; does not launch
  --print-env         print the environment the game would get; does not launch
  -h, --help          this help

Settings come from linux.env (see linux.env.example) and the environment.
EOF
}

# Pin XDG directories inside Flatpak if unset
if [[ -f /.flatpak-info ]]; then
    export XDG_DATA_HOME="${XDG_DATA_HOME:-$HOME/.local/share}"
    export XDG_CONFIG_HOME="${XDG_CONFIG_HOME:-$HOME/.config}"
    export XDG_CACHE_HOME="${XDG_CACHE_HOME:-$HOME/.cache}"
fi

# Source hardware-tier detection and FSR 4 helpers
# shellcheck source=lib/hwdetect.sh
source "$root/scripts/lib/hwdetect.sh"
# shellcheck source=lib/fsr4.sh
source "$root/scripts/lib/fsr4.sh"

# Snapshot caller-provided overrides so linux.env cannot clobber VAR=val launches or auto-bench presets.
_caller_override_vars=(
    LARP_UPSCALER_SCALE
    LARP_UPSCALER
    LARP_FRAME_GENERATION
    LARP_FRAME_GENERATOR
    LARP_FRAME_RATE
    LARP_FSR4
    LARP_FSR4_PROVIDER
    LARP_RT
    LARP_STREAM_THIN
    LARP_MIP_BIAS
    LARP_HDR
    LARP_HDR_PAPER_WHITE
    LARP_GPU_PERF
    LARP_SUBMIT_AHEAD
    LARP_QUEUE_TIMES
    LARP_RESOLUTION
)
declare -A _caller_overrides=()
for _var in "${_caller_override_vars[@]}"; do
    if [[ -n "${!_var:-}" ]]; then
        _caller_overrides["$_var"]="${!_var}"
    fi
done

# Optional persistent user env (never tracked in git)
config_files=()
for cfg in "${XDG_CONFIG_HOME:-$HOME/.config}/vodka-linux-amd/linux.env" "$root/linux.env"; do
    if [[ -f "$cfg" ]]; then
        # shellcheck disable=SC1090
        source "$cfg"
        config_files+=("$cfg")
    fi
done

for _var in "${!_caller_overrides[@]}"; do
    export "$_var=${_caller_overrides[$_var]}"
done
unset _caller_override_vars _caller_overrides _var

# Export non-empty engine overrides even when linux.env omitted `export`.
for _var in LARP_UPSCALER_SCALE LARP_UPSCALER LARP_FRAME_GENERATION LARP_FRAME_GENERATOR LARP_FRAME_RATE LARP_RT LARP_SUBMIT_AHEAD LARP_QUEUE_TIMES; do
    if [[ -n "${!_var:-}" ]]; then
        export "$_var"
    fi
done
unset _var

orig_args=("$@")
mode="run"
res_mode=""
hdr_flag=""
hud_flag="${VODKA_HUD:-}"
record_flag=""
log_file="/tmp/vodka_amd_play.log"
extra_args=()
while [[ $# -gt 0 ]]; do
    case "$1" in
        --aniso) LARP_ANISO_MIN="${2:?--aniso requires off, 2, 4, 8 or 16}"; shift 2 ;;
        --4k) res_mode="3840x2160"; shift ;;
        --1440p) res_mode="2560x1440"; shift ;;
        --portwatch)
            res_mode="3840x2160"
            export LARP_UPSCALER=fsr
            export LARP_UPSCALER_SCALE=67
            export LARP_FRAME_GENERATION=off
            export LARP_STREAM_THIN=off
            export LARP_RT=hardware
            shift
            ;;
        --resolution) res_mode="${2:?--resolution requires WxH}"; shift 2 ;;
        --) shift; extra_args+=("$@"); break ;;
        --hdr) hdr_flag="1"; shift ;;
        --sdr) hdr_flag="0"; shift ;;
        --card-times) export LARP_CARD_TIMES=1; shift ;;
        --hud) hud_flag="1"; shift ;;
        --record) hud_flag="1"; record_flag="1"; shift ;;
        --gamescope) export LARP_GAMESCOPE=1; shift ;;
        --log) log_file="${2:?--log requires a path}"; shift 2 ;;
        --check) mode="check"; shift ;;
        --detect) mode="detect"; shift ;;
        --print-env) mode="print-env"; shift ;;
        -h|--help) usage; exit 0 ;;
        *) extra_args+=("$1"); shift ;;
    esac
done

case "${LARP_ANISO_MIN:-off}" in
    off|0) unset LARP_ANISO_MIN ;;
    2|4|8|16) export LARP_ANISO_MIN ;;
    *) echo "error: --aniso or LARP_ANISO_MIN must be off, 2, 4, 8 or 16" >&2; exit 2 ;;
esac

# --check collects problems instead of stopping at the first one.
check_failures=0
check_warnings=0
check_line() {
    local level="$1" label="$2" detail="$3"
    case "$level" in
        ok) printf '  [ ok ] %-22s %s\n' "$label" "$detail" ;;
        info) printf '  [info] %-22s %s\n' "$label" "$detail" ;;
        warn) printf '  [warn] %-22s %s\n' "$label" "$detail"; check_warnings=$((check_warnings + 1)) ;;
        fail) printf '  [FAIL] %-22s %s\n' "$label" "$detail"; check_failures=$((check_failures + 1)) ;;
    esac
}
# Stops a launch; --check and --print-env only report it.
fail_or_report() {
    local label="$1" message="$2"
    if [[ "$mode" == "check" ]]; then
        check_line fail "$label" "$message"
    elif [[ "$mode" == "detect" ]]; then
        :
    elif [[ "$mode" == "print-env" ]]; then
        echo "warning: $message" >&2
    else
        echo "error: $message" >&2
        exit 1
    fi
}
# $HOME shown as ~ in reports.
tilde() {
    local p="$1"
    if [[ "$p" == "$HOME"/* ]]; then
        printf '~/%s' "${p#"$HOME"/}"
    else
        printf '%s' "$p"
    fi
}

if [[ "$mode" == "check" ]]; then
    echo "==> VODKA Linux+AMD readiness check (nothing is launched or changed)"
    if [[ ${#config_files[@]} -gt 0 ]]; then
        for cfg in "${config_files[@]}"; do
            check_line ok "linux.env" "sourced $(tilde "$cfg")"
        done
    else
        check_line info "linux.env" "none (copy linux.env.example to linux.env to set paths)"
    fi
fi

# Detect the same RADV driver the game will load.
if [[ -n "${MESA_ICD:-}" && -f "$MESA_ICD" ]]; then
    export VK_DRIVER_FILES="$MESA_ICD"
fi

# Detect hardware & apply tier defaults (${VAR:-tier} so explicit settings win)
hw_detect
if [[ "${res_mode,,}" == auto ]]; then
    unset LARP_RESOLUTION
    res_mode=""
fi
res_from_tier=0
[[ -z "$res_mode" && -z "${LARP_RESOLUTION:-}" ]] && res_from_tier=1
hw_apply_defaults
# A tier default larger than the display only costs GPU time: use the largest
# supported size that fits the display instead (an explicit size is kept).
res_display=""
if (( res_from_tier == 1 )) && res_display="$(hw_display_size "${PROTON_DIR:+$PROTON_DIR/files/bin/xrandr}")"; then
    if res_fit="$(hw_fit_resolution "$res_display" "$LARP_RESOLUTION" "$root/scripts/lib/resolutions.txt")"; then
        LARP_RESOLUTION="$res_fit"
    fi
fi

# Tier defaults can be plain shell variables when the value came from linux.env.
# Always export the final choice, including the handheld tier.
LARP_RESOLUTION="${res_mode:-$LARP_RESOLUTION}"
export LARP_RESOLUTION="${LARP_RESOLUTION,,}"
if [[ ! "$LARP_RESOLUTION" =~ ^[0-9]+x[0-9]+$ ]] ||
   ! grep -Fxq -- "$LARP_RESOLUTION" "$root/scripts/lib/resolutions.txt"; then
    echo "error: unsupported resolution '$LARP_RESOLUTION'. Choose one of: $(xargs < "$root/scripts/lib/resolutions.txt")" >&2
    exit 2
fi
if [[ "$mode" == "check" ]]; then
    check_line ok "Output" "$LARP_RESOLUTION${res_display:+ (display $res_display)}"
fi

# Nested gamescope: the game renders at LARP_RESOLUTION in gamescope's own
# X server, and gamescope scales the frames to a window the size of the
# display. A 4K run (PortWatch Lab's 1440p->4K FSR Quality) then works on a
# 1080p monitor. The launch runs again inside it, where HW_GAMESCOPE is 1.
# LARP_GAMESCOPE_OUTPUT sets the window size and LARP_GAMESCOPE_ARGS adds
# gamescope options. Wayland HDR10 is not used inside gamescope.
if [[ "${LARP_GAMESCOPE:-0}" =~ ^(1|on|yes|true)$ && "$HW_GAMESCOPE" != "1" && -z "${LARP_GAMESCOPE_INNER:-}" ]]; then
    gs_bin="${LARP_GAMESCOPE_BIN:-$(command -v gamescope || true)}"
    gs_output="${LARP_GAMESCOPE_OUTPUT:-${res_display:-$(hw_display_size "${PROTON_DIR:+$PROTON_DIR/files/bin/xrandr}" || true)}}"
    [[ "$gs_output" =~ ^[0-9]+x[0-9]+$ ]] || gs_output="$LARP_RESOLUTION"
    gs_args=()
    if [[ -n "${LARP_GAMESCOPE_ARGS:-}" ]]; then
        read -r -a gs_args <<<"$LARP_GAMESCOPE_ARGS"
    fi
    if [[ "$mode" == "check" ]]; then
        if [[ -n "$gs_bin" && -x "$gs_bin" ]]; then
            check_line ok "gamescope" "renders ${LARP_RESOLUTION}, shown at ${gs_output} ($(tilde "$gs_bin"))"
        else
            fail_or_report "gamescope" "LARP_GAMESCOPE is on but gamescope is not installed (or set LARP_GAMESCOPE_BIN)"
        fi
    elif [[ "$mode" == "run" ]]; then
        if [[ -z "$gs_bin" || ! -x "$gs_bin" ]]; then
            echo "error: --gamescope: gamescope is not installed (or set LARP_GAMESCOPE_BIN)" >&2
            exit 2
        fi
        echo "==> gamescope: rendering ${LARP_RESOLUTION}, shown at ${gs_output}"
        exec "$gs_bin" -w "${LARP_RESOLUTION%x*}" -h "${LARP_RESOLUTION#*x}" \
            -W "${gs_output%x*}" -H "${gs_output#*x}" -f --force-grab-cursor "${gs_args[@]}" \
            -- env LARP_GAMESCOPE_INNER=1 "$root/scripts/run-linux.sh" "${orig_args[@]}"
    fi
fi
if [[ -n "${LARP_GAMESCOPE_INNER:-}" && "$HW_GAMESCOPE" != "1" ]]; then
    # gamescope did not say it is there (GAMESCOPE_WAYLAND_DISPLAY):
    # still treat the display as gamescope's.
    HW_GAMESCOPE=1
fi

# Locate vodka.exe (dist layout beside script, or cargo target)
vodka_exe="${VODKA_EXE:-}"
if [[ -z "$vodka_exe" ]]; then
    for cand in "$root/vodka.exe" "$root/target/x86_64-pc-windows-msvc/release/vodka.exe"; do
        if [[ -f "$cand" ]]; then
            vodka_exe="$cand"
            break
        fi
    done
fi
if [[ -z "$vodka_exe" || ! -f "$vodka_exe" ]]; then
    fail_or_report "vodka.exe" "vodka.exe not found. Run $root/scripts/build-linux.sh first."
    vodka_exe=""
elif [[ "$mode" == "check" ]]; then
    check_line ok "vodka.exe" "$(tilde "$vodka_exe")"
fi

# Locate game executable
game_exe="${GAME_EXE:-}"
if [[ -z "$game_exe" && -n "${GAME_DIR:-}" ]]; then
    game_exe="$GAME_DIR/game_scarlett_master.exe"
fi
if [[ -z "$game_exe" || ! -f "$game_exe" ]]; then
    fail_or_report "game" "Set GAME_EXE to game_scarlett_master.exe or GAME_DIR to its containing folder."
elif [[ "$mode" == "check" ]]; then
    check_line ok "game" "game_scarlett_master.exe found"
fi
game_win="Z:${game_exe//\//\\}"

# The name Proton gives itself (second field of its `version` file, e.g.
# "GE-Proton11-17"), else the folder's name ("Proton-GE Latest" folders
# hold whatever release was unpacked last).
proton_name() {
    local name=""
    if [[ -r "$1/version" ]]; then
        name="$(awk 'NR == 1 { print $NF }' "$1/version" 2>/dev/null || true)"
    fi
    printf '%s\n' "${name:-$(basename "$1")}"
}

# Locate Proton via hw_find_proton (sort -Vr, Flatpak/system/libraryfolders.vdf, skips GE-Proton11 < 11-16)
proton_auto=0
if [[ -z "${PROTON_DIR:-}" ]]; then
    proton_auto=1
    PROTON_DIR="$(hw_find_proton || true)"
fi
wine_bin="${PROTON_DIR:+$PROTON_DIR/files/bin/wine}"
if [[ -z "$wine_bin" || ! -x "$wine_bin" ]]; then
    fail_or_report "Proton" "Proton wine binary not found. Install GE-Proton (e.g. with ProtonUp-Qt) or set PROTON_DIR."
    PROTON_DIR="${PROTON_DIR:-}"
    wine_bin=""
fi
proton_desc="none"
proton_warning=""
if [[ -n "$wine_bin" ]]; then
    proton_label="$(proton_name "$PROTON_DIR")"
    proton_desc="$proton_label"
    if [[ "$proton_auto" == "1" ]]; then
        proton_desc="$proton_desc (newest found)"
    fi
    if [[ "$proton_label" =~ ^GE-Proton11-([0-9]+) ]] && (( BASH_REMATCH[1] < 16 )); then
        proton_warning="$proton_label is older than GE-Proton11-16; earlier GE-Proton11 builds are reported to crash RADV once host ray tracing starts. Update GE-Proton."
    elif [[ "$proton_label" != GE-Proton* ]]; then
        proton_warning="$proton_label is not GE-Proton: VODKA is tested with GE-Proton (Wayland HDR layer, run outside the Steam Linux Runtime). It may work, but GE-Proton is the supported choice."
    fi
    if [[ "$mode" == "check" ]]; then
        check_line ok "Proton" "$proton_desc at $(tilde "$PROTON_DIR")"
        if [[ -n "$proton_warning" ]]; then
            check_line warn "Proton version" "$proton_warning"
        fi
    fi
fi

# Wine / Proton prefix (run wine directly so CUI stdout/stderr logs are preserved).
# Running wine directly skips the `proton` script, and with it Proton's own
# prefix setup (vkd3d-proton and DXVK copied into system32, d3d12=n), which
# is done below instead.
export STEAM_COMPAT_CLIENT_INSTALL_PATH="${STEAM_COMPAT_CLIENT_INSTALL_PATH:-$HOME/.local/share/Steam}"
export STEAM_COMPAT_DATA_PATH="${STEAM_COMPAT_DATA_PATH:-${XDG_DATA_HOME:-$HOME/.local/share}/vodka-linux-amd/proton_compat}"
export WINEPREFIX="${WINEPREFIX:-$STEAM_COMPAT_DATA_PATH/pfx}"
export WINESERVER="${WINESERVER:-$PROTON_DIR/files/bin/wineserver}"
if [[ -n "$PROTON_DIR" && -d "$PROTON_DIR/files/lib/x86_64-linux-gnu" ]]; then
    export LD_LIBRARY_PATH="$PROTON_DIR/files/lib/x86_64-linux-gnu${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
fi
export WINEDEBUG="${WINEDEBUG:--all}"

# A command the Wine processes run inside, split on spaces: an FHS runtime
# such as steam-run where the host has no 32-bit loader (NixOS). Wine starts
# 32-bit helpers from Proton's i386-unix on every launch, and those need
# /lib/ld-linux.so.2 and 32-bit libraries.
wine_wrapper=()
if [[ -n "${LARP_WINE_WRAPPER:-}" ]]; then
    read -r -a wine_wrapper <<<"$LARP_WINE_WRAPPER"
fi
if [[ "$mode" == "check" && -n "$PROTON_DIR" ]]; then
    if (( ${#wine_wrapper[@]} > 0 )); then
        if command -v "${wine_wrapper[0]}" >/dev/null 2>&1; then
            check_line ok "Wine wrapper" "${wine_wrapper[*]}"
        else
            fail_or_report "Wine wrapper" "LARP_WINE_WRAPPER names '${wine_wrapper[0]}', which is not installed"
        fi
    elif [[ -d "$PROTON_DIR/files/lib/wine/i386-unix" && ! -e /lib/ld-linux.so.2 ]]; then
        check_line warn "32-bit runtime" "no /lib/ld-linux.so.2 for Proton's 32-bit helpers: Wine will not start. Set LARP_WINE_WRAPPER to an FHS runtime (e.g. steam-run) or install 32-bit glibc"
    fi
fi
sys32="$WINEPREFIX/drive_c/windows/system32"

# Linux + AMD RADV stack
export AMD_VULKAN_ICD=RADV
if [[ -n "${RADV_PERFTEST:-}" ]]; then
    export RADV_PERFTEST
fi
if [[ -n "${RADV_EXPERIMENTAL:-}" ]]; then
    export RADV_EXPERIMENTAL
fi
export GLIBC_TUNABLES="${GLIBC_TUNABLES:-glibc.pthread.rseq=0}"
export WINEFSYNC="${WINEFSYNC:-1}"
export SDL_JOYSTICK_DISABLE_UDEV="${SDL_JOYSTICK_DISABLE_UDEV:-1}"

# Resolve FSR 4 mode & provider (sets LARP_FSR_VERSION, LARP_FSR_FG_VERSION=3.1, amdxc_ovr, unsets watermarks/PROTON_FSR4_UPGRADE)
if [[ "$mode" != "run" ]]; then
    FSR4_DRY_RUN=1 fsr4_resolve
else
    fsr4_resolve
fi

# Do NOT set RADV_DEBUG=nosmemmitigation here: VODKA allocates VK_BUFFER_CREATE_SPARSE_RESIDENCY_BIT
# reserved buffers (RT structures, positions pool, streamed geometry), so disabling RADV's null-PRT SMEM
# mitigation causes unmapped sparse page reads to hang gfx_0.0.0 and trigger a GPU reset.
if [[ -z "${LSFG_PROCESS:-}" ]]; then
    export DISABLE_LSFG=1
fi
if [[ -z "${LSFGVK_PROFILE:-}" ]]; then
    export DISABLE_LSFGVK=1
fi

# vkd3d-proton is required: Wine's builtin d3d12 (upstream vkd3d) cannot make
# the host device next to DXVK's dxgi ("Unknown interface query 17399d75",
# 0x80004002) and has no enhanced barriers. By default Proton's own
# vkd3d-proton is used; VKD3D_DLL_DIR points at a custom build instead
# (e.g. a vkd3d-proton build tree's libs/, or a release's x64/ folder).
proton_wine_lib=""
for cand in "$PROTON_DIR/files/lib/wine" "$PROTON_DIR/files/lib64/wine"; do
    if [[ -n "$PROTON_DIR" && -d "$cand/vkd3d-proton" ]]; then
        proton_wine_lib="$cand"
        break
    fi
done
proton_vkd3d_dir="${proton_wine_lib:+$proton_wine_lib/vkd3d-proton/x86_64-windows}"
proton_dxvk_dir="${proton_wine_lib:+$proton_wine_lib/dxvk/x86_64-windows}"

vkd3d_d3d12=""
vkd3d_d3d12core=""
vkd3d_from=""
vkd3d_version=""
vkd3d_custom=0
if [[ -n "${VKD3D_DLL_DIR:-}" ]]; then
    for layout in "d3d12/d3d12.dll d3d12core/d3d12core.dll" "d3d12.dll d3d12core.dll" "x64/d3d12.dll x64/d3d12core.dll"; do
        read -r a b <<<"$layout"
        if [[ -f "$VKD3D_DLL_DIR/$a" && -f "$VKD3D_DLL_DIR/$b" ]]; then
            vkd3d_d3d12="$VKD3D_DLL_DIR/$a"
            vkd3d_d3d12core="$VKD3D_DLL_DIR/$b"
            break
        fi
    done
    if [[ -n "$vkd3d_d3d12" ]]; then
        vkd3d_custom=1
        vkd3d_from="VKD3D_DLL_DIR"
        sum="$(sha256sum "$vkd3d_d3d12core" 2>/dev/null | cut -c1-12 || true)"
        vkd3d_version="custom build (d3d12core sha256 ${sum:-unknown})"
        # A build tree inside a vkd3d(-proton) checkout: its commit too.
        vkd3d_git="$(dirname "$vkd3d_d3d12core")"
        vkd3d_top="$(git -C "$vkd3d_git" rev-parse --show-toplevel 2>/dev/null || true)"
        if [[ "$(basename "${vkd3d_top:-none}")" == *vkd3d* ]]; then
            vkd3d_desc="$(git -C "$vkd3d_git" describe --always --tags --dirty 2>/dev/null || true)"
            if [[ -n "$vkd3d_desc" ]]; then
                vkd3d_version="custom build $vkd3d_desc (d3d12core sha256 ${sum:-unknown})"
            fi
        fi
    else
        msg="VKD3D_DLL_DIR has no d3d12.dll + d3d12core.dll (looked for d3d12/, flat and x64/ layouts); using Proton's vkd3d-proton"
        if [[ "$mode" == "check" ]]; then
            check_line warn "VKD3D_DLL_DIR" "$msg"
        else
            echo "warning: $msg" >&2
        fi
    fi
fi
if [[ -z "$vkd3d_d3d12" && -n "$proton_vkd3d_dir" && -f "$proton_vkd3d_dir/d3d12.dll" && -f "$proton_vkd3d_dir/d3d12core.dll" ]]; then
    vkd3d_d3d12="$proton_vkd3d_dir/d3d12.dll"
    vkd3d_d3d12core="$proton_vkd3d_dir/d3d12core.dll"
    vkd3d_from="${proton_label:-Proton}"
    # "<commit> vkd3d-proton (vkd3d-1.1-5799-g16ff748bd)"
    vkd3d_version="$(sed -n 's/.*(\(.*\)).*/\1/p' "$proton_wine_lib/vkd3d-proton/version" 2>/dev/null | head -n 1 || true)"
    vkd3d_version="${vkd3d_version:-unknown version}"
fi
dxvk_dxgi=""
if [[ -n "$proton_dxvk_dir" && -f "$proton_dxvk_dir/dxgi.dll" ]]; then
    dxvk_dxgi="$proton_dxvk_dir/dxgi.dll"
fi
if [[ -z "$vkd3d_d3d12" ]]; then
    fail_or_report "vkd3d-proton" "no vkd3d-proton found (Proton has no files/lib/wine/vkd3d-proton, VKD3D_DLL_DIR unset or empty): use GE-Proton or set VKD3D_DLL_DIR."
fi

vkd3d_cfg="pipeline_library_app_cache"
if [[ "${LARP_VKD3D_HEAP_ROBUSTNESS:-0}" != "1" ]]; then
    vkd3d_cfg="$vkd3d_cfg,no_default_heap_robustness"
fi
if [[ "$vkd3d_custom" == "1" ]]; then
    vkd3d_cfg="$vkd3d_cfg,memory_allocator_skip_image_heap_clear"
fi
dll_overrides="d3d12=n;d3d12core=n;dxgi=n,b;d3dcompiler_47=n,b;${amdxc_ovr};winemenubuilder.exe=d"

# Native Wayland HDR10 (winewayland.drv + VkLayer_GE_hdr_colorspace); skipped under gamescope
wayland_drv="$PROTON_DIR/files/lib/wine/x86_64-windows/winewayland.drv"
hdr_layer_dir="$PROTON_DIR/files/share/hdr-colorspace/explicit_layer.d"
if [[ "$HW_GAMESCOPE" == "1" ]]; then
    want_hdr="0"
elif [[ -n "$hdr_flag" ]]; then
    want_hdr="$hdr_flag"
elif [[ -n "${LARP_HDR:-}" ]]; then
    want_hdr="$LARP_HDR"
elif [[ -n "${WAYLAND_DISPLAY:-}" && -f "$wayland_drv" ]]; then
    want_hdr="1"
else
    want_hdr="0"
fi
display_desc="${WINE_GRAPHICS_DRIVER:-x11} (SDR)"
if [[ "$HW_GAMESCOPE" == "1" ]]; then
    display_desc="gamescope"
    export LARP_HDR="${LARP_HDR:-0}"
elif [[ "$want_hdr" == "1" && -n "${WAYLAND_DISPLAY:-}" && -f "$wayland_drv" ]]; then
    export WINE_GRAPHICS_DRIVER=wayland
    export WINE_USE_EGL=1
    export WINE_DISABLE_FULLSCREEN_HACK=1
    export WINE_MOVE_HACK=1
    export DXVK_HDR=1
    export WAYLANDDRV_FORCE_HDR="${WAYLANDDRV_FORCE_HDR:-1}"
    if [[ -z "${WAYLANDDRV_PRIMARY_MONITOR:-}" ]]; then
        xrandr_bin="$PROTON_DIR/files/bin/xrandr"
        if [[ ! -x "$xrandr_bin" ]]; then
            xrandr_bin="$(command -v xrandr || true)"
        fi
        if [[ -n "$xrandr_bin" && -x "$xrandr_bin" ]]; then
            primary_mon="$("$xrandr_bin" 2>/dev/null | awk 'found == 0 && $2 == "connected" && $3 == "primary" { print $1; found = 1 }' || true)"
            if [[ -n "$primary_mon" ]]; then
                export WAYLANDDRV_PRIMARY_MONITOR="$primary_mon"
            fi
        fi
    fi
    dll_overrides="$dll_overrides;winewayland.drv=b"
    if [[ -d "$hdr_layer_dir" ]]; then
        export VK_ADD_LAYER_PATH="$hdr_layer_dir${VK_ADD_LAYER_PATH:+:$VK_ADD_LAYER_PATH}"
        if [[ -n "${VK_LAYER_PATH:-}" ]]; then
            export VK_LAYER_PATH="$hdr_layer_dir:$VK_LAYER_PATH"
        fi
        export WINE_HDR_COLORSPACE_LAYER=1
    fi
    export LARP_HDR=1
    export LARP_HDR_PAPER_WHITE="${LARP_HDR_PAPER_WHITE:-150}"
    display_desc="wayland (HDR10, primary=${WAYLANDDRV_PRIMARY_MONITOR:-auto}, paper_white=${LARP_HDR_PAPER_WHITE} nits)"
else
    export LARP_HDR=0
fi

export VKD3D_CONFIG="${VKD3D_CONFIG:-$vkd3d_cfg}${VKD3D_CONFIG_EXTRA:+,$VKD3D_CONFIG_EXTRA}"

# Runtime data and cache folders
data_root="${LARP_DATA_LINUX:-${XDG_DATA_HOME:-$HOME/.local/share}/vodka-linux-amd/data}"
cache_root="${LARP_CACHE_LINUX:-${XDG_CACHE_HOME:-$HOME/.cache}/vodka-linux-amd}"

# Optional MangoHud overlay (Vulkan layer): FPS, 1%/0.1% lows, frame times, GPU stats.
if [[ "$hud_flag" == "1" ]]; then
    if [[ -f /usr/share/vulkan/implicit_layer.d/MangoHud.x86_64.json || -n "$(command -v mangohud)" ]]; then
        export MANGOHUD=1
        if [[ -z "${MANGOHUD_CONFIGFILE:-}" ]]; then
            # The preset, plus where its per-frame logs go (every frame, as
            # the Lab's frame-time log needs). auto-bench brings its own.
            mango_logs="$cache_root/mangohud-logs"
            MANGOHUD_CONFIGFILE="$root/config/mangohud.conf"
            if [[ "$mode" == "run" ]] && mkdir -p "$mango_logs" &&
                { cat "$root/config/mangohud.conf"
                  printf 'output_folder=%s\nlog_interval=0\ntoggle_logging=Shift_L+F2\n' "$mango_logs"
                  [[ -n "$record_flag" ]] && printf 'autostart_log=1\n'
                } > "$cache_root/mangohud.conf"; then
                MANGOHUD_CONFIGFILE="$cache_root/mangohud.conf"
            fi
            export MANGOHUD_CONFIGFILE
        fi
    else
        echo "warning: --hud requested but MangoHud is not installed" >&2
    fi
fi

# Whether a WINEDLLOVERRIDES value loads `$2` native first ("d3d12=n",
# "d3d12,d3d12core=n,b", "d3d12.dll=n").
override_is_native() {
    local entry names name want="$2"
    local -a entries list
    IFS=';' read -ra entries <<<"$1"
    for entry in "${entries[@]}"; do
        [[ "$entry" == *=* ]] || continue
        names="${entry%%=*}"
        IFS=',' read -ra list <<<"$names"
        for name in "${list[@]}"; do
            name="${name%.dll}"
            if [[ "$name" == "$want" ]]; then
                [[ "${entry#*=}" == n* ]] && return 0
                return 1
            fi
        done
    done
    return 1
}
overrides_warning=""
if [[ -n "${WINEDLLOVERRIDES:-}" ]]; then
    if ! override_is_native "$WINEDLLOVERRIDES" d3d12 || ! override_is_native "$WINEDLLOVERRIDES" d3d12core; then
        overrides_warning="WINEDLLOVERRIDES is set without d3d12=n;d3d12core=n: Wine's builtin d3d12 loads instead of vkd3d-proton and VODKA stops at startup (no host D3D12 device, exit code 112). Add 'd3d12=n;d3d12core=n;' to it, or unset it to use the script's default."
    fi
fi
export WINEDLLOVERRIDES="${WINEDLLOVERRIDES:-$dll_overrides}"

# Runtime data, cache, and upscaler/FG paths
if [[ "$mode" == "run" ]]; then
    mkdir -p "$data_root/7952987A" "$cache_root/mesa-cache" "$cache_root/vkd3d-cache"
    # Seed crisp, sharp RadeonVI visual defaults on first launch (without locking F10 toggles).
    if [[ ! -f "$data_root/7952987A/settings.ini" ]]; then
        cat > "$data_root/7952987A/settings.ini" <<'EOF'
[picture]
frame_rate = 60
upscaler = fsr
upscaler_mode = quality
frame_generation = off
upscaler_sharpening = 0.4
depth_of_field = off
heat_haze = off
motion_blur = off
EOF
    fi
fi
export LARP_DATA_DIR="${LARP_DATA_DIR:-Z:${data_root//\//\\}}"
export LARP_CACHE_DIR="${LARP_CACHE_DIR:-Z:${cache_root//\//\\}}"
export MESA_SHADER_CACHE_DIR="${MESA_SHADER_CACHE_DIR:-$cache_root/mesa-cache}"
export VKD3D_SHADER_CACHE_PATH="${VKD3D_SHADER_CACHE_PATH:-$cache_root/vkd3d-cache}"

runtime_dir="${VODKA_RUNTIME_DIR:-$root}"
# The runtimes in VODKA_RUNTIME_DIR, else ones packaged beside vodka.exe (a
# read-only install such as the Nix package can carry fsr/ and the shader
# compiler there).
runtime_file() {
    local dir
    for dir in "$runtime_dir" "$root"; do
        if [[ -e "$dir/$1" ]]; then
            printf '%s
' "$dir/$1"
            return 0
        fi
    done
    return 1
}
if [[ -z "${LARP_FSR_PATH:-}" ]] && fsr_dir="$(runtime_file fsr)" && [[ -d "$fsr_dir" ]]; then
    export LARP_FSR_PATH="Z:${fsr_dir//\//\\}"
fi
if [[ -z "${LARP_XESS_PATH:-}" ]] && xess_dir="$(runtime_file xess)" && [[ -d "$xess_dir" ]]; then
    export LARP_XESS_PATH="Z:${xess_dir//\//\\}"
fi
if [[ -z "${LARP_SDL_PATH:-}" ]] && sdl_dll="$(runtime_file SDL3.dll)" && [[ -f "$sdl_dll" ]]; then
    sdl_dir="$(dirname "$sdl_dll")"
    export LARP_SDL_PATH="Z:${sdl_dir//\//\\}"
fi
native_d3dc="$(runtime_file d3dcompiler_47.dll || true)"

# AMD + Linux VODKA tuning (tier-independent defaults; tier defaults set by hw_apply_defaults)
export LARP_AGILITY="${LARP_AGILITY:-0}"
export LARP_SEPARATE_UI_4K="${LARP_SEPARATE_UI_4K:-1}"
export LARP_VSYNC="${LARP_VSYNC:-0}"
export LARP_NO_TEARING="${LARP_NO_TEARING:-1}"
export LARP_OPT_FEED_UNLOCKED="${LARP_OPT_FEED_UNLOCKED:-0}"
export LARP_HEAP_GAP="${LARP_HEAP_GAP:-4096}"
export LARP_ASYNC_COMPUTE="${LARP_ASYNC_COMPUTE:-1}"
export LARP_AMD_GRAPHICS_REPLACE="${LARP_AMD_GRAPHICS_REPLACE:-1}"
# Also handle simple assignments from linux.env without an export prefix.
export LARP_PERF_OVERLAY="${LARP_PERF_OVERLAY:-0}"
export LARP_OBJECT_DIRECT="${LARP_OBJECT_DIRECT:-0}"
export LARP_ULTRAWIDE
export LARP_MIP_BIAS="${LARP_MIP_BIAS:-auto-soft}"
export LARP_WEATHER_FIX="${LARP_WEATHER_FIX:-1}"
export LARP_NO_LIVE_QUADS="${LARP_NO_LIVE_QUADS:-0}"
export LARP_DEFER_LISTS="${LARP_DEFER_LISTS:-1}"
export LARP_FAST_HEAP_TABLES="${LARP_FAST_HEAP_TABLES:-1}"
# Startup preload of the graphics pipelines drawn in earlier runs (plus bake
# and cull) is upstream's LARP_PRELOAD_NO_DEPTH (default drawn under Wine).
# The old LARP_KEEP_DRAWN_PIPELINES=0 bisect switch maps to it being off.
case "${LARP_KEEP_DRAWN_PIPELINES:-}" in
    0|off|false|no) export LARP_PRELOAD_NO_DEPTH="${LARP_PRELOAD_NO_DEPTH:-off}" ;;
esac
unset LARP_KEEP_DRAWN_PIPELINES
export LARP_PRELOAD_NO_DEPTH="${LARP_PRELOAD_NO_DEPTH:-drawn}"
# The fed graphics heap in ReBAR (GPU_UPLOAD) memory, written in place behind
# upstream's per-stripe guard (LARP_HEAP_DIRECT, LarpCity #5707). Replaces the
# unguarded LARP_FED_REBAR path; LARP_FED_REBAR=0 still turns it off.
case "${LARP_FED_REBAR:-}" in
    0|off|false|no) export LARP_HEAP_DIRECT="${LARP_HEAP_DIRECT:-0}" ;;
esac
unset LARP_FED_REBAR
export LARP_HEAP_DIRECT="${LARP_HEAP_DIRECT:-1}"
# Some boot movies must complete before the title can open its main menu.
export LARP_SKIP_INTRO="${LARP_SKIP_INTRO:-off}"
export LARP_DRIVER_CACHE_TRIM="${LARP_DRIVER_CACHE_TRIM:-0}"
export LARP_OPT_RELEASE_HELD="${LARP_OPT_RELEASE_HELD:-1}"
export LARP_GUARD_HOT="${LARP_GUARD_HOT:-40}"
export LARP_CONSOLE="${LARP_CONSOLE:-series-x}"

amd_card="$HW_GPU_DEV"
card_budget_mb="${LARP_CARD_BUDGET_MB:-}"
budget_args=()
has_card_budget=0
for arg in "${extra_args[@]}"; do
    if [[ "$arg" == "--card-budget" || "$arg" == --card-budget=* ]]; then
        has_card_budget=1
        break
    fi
done
if (( has_card_budget == 0 )) && [[ -n "$card_budget_mb" && "$card_budget_mb" != "0" ]]; then
    budget_args=(--card-budget "$card_budget_mb")
fi

cpu_gov=""
if [[ -r /sys/devices/system/cpu/cpu0/cpufreq/scaling_governor ]]; then
    cpu_gov="$(</sys/devices/system/cpu/cpu0/cpufreq/scaling_governor)"
fi
launch_prefix=()
if [[ "${LARP_IONICE:-1}" != "0" ]] && command -v ionice >/dev/null 2>&1; then
    launch_prefix+=(ionice -c 2 -n 0)
fi
if [[ "${LARP_GAMEMODE:-1}" != "0" ]] && command -v gamemoderun >/dev/null 2>&1; then
    launch_prefix+=(gamemoderun)
fi

# ---- AMD GPU performance level for the run (LARP_GPU_PERF=0 leaves the driver default) ----
# With the driver's default ("auto") the card's clock follows the load, and a
# frame-paced load lets it settle well below its top state: lower and less
# even frame rates. The level is written directly when the user may (a udev
# rule giving a group write access, as the Nix module's gpuPerf option sets
# up), else through GameMode's helper, which sets it without a password for
# members of the "gamemode" group. It goes back to "auto" when the run ends,
# however it ends.
gpu_perf_note=""
# The AMD card with the most VRAM whose level can be read: sets
# gpu_level_file and gpu_card, or fails.
gpu_perf_card() {
    local dev best="" best_vram=-1 vram
    for dev in /sys/class/drm/card[0-9]*/device; do
        [[ -r "$dev/vendor" && "$(<"$dev/vendor")" == "0x1002" ]] || continue
        [[ -r "$dev/power_dpm_force_performance_level" ]] || continue
        vram=0
        if [[ -r "$dev/mem_info_vram_total" ]]; then
            vram="$(<"$dev/mem_info_vram_total")"
        fi
        if (( vram > best_vram )); then
            best="$dev"
            best_vram="$vram"
        fi
    done
    [[ -n "$best" ]] || return 1
    gpu_level_file="$best/power_dpm_force_performance_level"
    gpu_card="${best%/device}"
    gpu_card="${gpu_card##*/card}"
}
# How this user may set the level: sets gpu_helper to "direct" or GameMode's
# gpuclockctl, or fails.
gpu_perf_helper() {
    gpu_helper=""
    if [[ -w "$gpu_level_file" ]]; then
        # Writable by this user: no helper, no polkit.
        gpu_helper=direct
        return 0
    fi
    # LARP_GPUCLOCKCTL, the distribution paths, then the libexec/ of the
    # GameMode that gamemoderun belongs to (NixOS keeps it in the store;
    # its polkit policy names that path).
    local gamemode_prefix="" gamemoderun_bin candidate
    if gamemoderun_bin="$(command -v gamemoderun 2>/dev/null)"; then
        gamemode_prefix="$(dirname "$(dirname "$(readlink -f "$gamemoderun_bin")")")"
    fi
    for candidate in ${LARP_GPUCLOCKCTL:+"$LARP_GPUCLOCKCTL"} /usr/lib/gamemode/gpuclockctl /usr/libexec/gpuclockctl \
                     /usr/lib/x86_64-linux-gnu/gamemode/gpuclockctl ${gamemode_prefix:+"$gamemode_prefix/libexec/gpuclockctl"}; do
        if [[ -x "$candidate" ]]; then
            gpu_helper="$candidate"
            break
        fi
    done
    [[ -n "$gpu_helper" ]] && command -v pkexec >/dev/null 2>&1 && [[ " $(id -nG) " == *" gamemode "* ]]
}
gpu_perf_raise() {
    if [[ "${LARP_GPU_PERF:-auto}" =~ ^(0|off|no|false)$ ]]; then
        return 0
    fi
    gpu_perf_card || return 0
    local level_file="$gpu_level_file" card="$gpu_card"
    local marker="${XDG_RUNTIME_DIR:-/tmp}/larp-gpu-perf-card$card"
    local level
    level="$(<"$level_file")"
    # Only a level this script may put back: the default, or one an earlier
    # run of it left behind.
    if [[ "$level" != "auto" && ! ( "$level" == "high" && -e "$marker" ) ]]; then
        gpu_perf_note="performance level '$level' (set outside this script, left as it is)"
        return 0
    fi
    local helper
    if ! gpu_perf_helper; then
        gpu_perf_note="performance level 'auto' (tip: install GameMode and join the 'gamemode' group, or make $level_file writable for your user, to hold the card's top power state while playing)"
        return 0
    fi
    helper="$gpu_helper"
    if [[ "$level" != "high" ]]; then
        if [[ "$helper" == direct ]]; then
            printf 'high\n' > "$level_file" 2>/dev/null || true
        else
            timeout 10 pkexec "$helper" "$card" set high </dev/null >/dev/null 2>&1 || true
        fi
    fi
    if [[ "$(<"$level_file")" != "high" ]]; then
        if [[ "$helper" == direct ]]; then
            gpu_perf_note="performance level 'auto' (writing $level_file did not raise it)"
        else
            gpu_perf_note="performance level 'auto' (GameMode's helper could not raise it)"
        fi
        return 0
    fi
    : > "$marker" 2>/dev/null || true
    gpu_perf_note="performance level 'high' for this run, back to 'auto' when it ends (LARP_GPU_PERF=0 turns this off)"
    # The launch below replaces this shell, so its process id is the run's.
    # A watcher in a session of its own outlives any way the run is stopped.
    local run_pid=$$
    setsid bash -c '
        while kill -0 "$1" 2>/dev/null; do sleep 2; done
        if [[ "$2" == direct ]]; then
            printf "auto\n" > "$5" 2>/dev/null
        else
            timeout 10 pkexec "$2" "$3" set auto </dev/null >/dev/null 2>&1
        fi
        rm -f "$4"
    ' larp-gpu-perf "$run_pid" "$helper" "$card" "$marker" "$level_file" </dev/null >/dev/null 2>&1 &
    disown 2>/dev/null || true
}

# ---- What a DLL file is (Wine writes "Wine builtin DLL" at 0x40 of its PE builtins) ----
dll_marker() {
    { dd if="$1" bs=1 skip=64 count=16 2>/dev/null || true; } | tr -d '\000'
}
dll_is_wine_builtin() {
    [[ -f "$1" && "$(dll_marker "$1")" == "Wine builtin DLL" ]]
}
# "missing", "wine-builtin", "same" (identical to $2) or "other".
dll_state() {
    local file="$1" want="${2:-}"
    if [[ ! -e "$file" ]]; then
        echo missing
    elif dll_is_wine_builtin "$file"; then
        echo wine-builtin
    elif [[ -n "$want" ]] && cmp -s "$file" "$want"; then
        echo same
    else
        echo other
    fi
}

if [[ "$mode" == "detect" ]]; then
    printf 'tier=%s gen=%s gc=%s apu=%s pci=%s did=%s vram_mb=%s rebar=%s ram_mb=%s mesa=%s os=%s flatpak=%s gamescope=%s fsr4=%s provider=%s card_budget_mb=%s res=%s\n' \
        "$HW_TIER" "$HW_GPU_GEN" "$HW_GPU_GC" "$HW_GPU_IS_APU" "${HW_GPU_PCI:-none}" "${HW_GPU_DID:-none}" \
        "$HW_GPU_VRAM_MB" "$HW_GPU_REBAR" "$HW_RAM_MB" "$HW_MESA_SHORT" "$HW_OS" "$HW_FLATPAK" "$HW_GAMESCOPE" \
        "$FSR4_MODE" "$FSR4_PROVIDER" "${card_budget_mb:-0}" "$LARP_RESOLUTION"
    exit 0
fi

if [[ "$mode" == "check" ]]; then
    # Prefix
    if [[ -f "$WINEPREFIX/system.reg" ]]; then
        check_line ok "Wine prefix" "initialised at $(tilde "$WINEPREFIX")"
    elif [[ -d "$WINEPREFIX" ]]; then
        check_line warn "Wine prefix" "$(tilde "$WINEPREFIX") exists but is not initialised; the next launch runs wineboot first"
    else
        check_line info "Wine prefix" "$(tilde "$WINEPREFIX") does not exist yet; the next launch creates it"
    fi

    # vkd3d-proton: the source the launch uses, and what the prefix holds
    if [[ -n "$vkd3d_d3d12" ]]; then
        check_line ok "vkd3d-proton" "$vkd3d_version from $vkd3d_from"
    fi
    for dll in d3d12 d3d12core; do
        src="$vkd3d_d3d12"
        [[ "$dll" == d3d12core ]] && src="$vkd3d_d3d12core"
        case "$(dll_state "$sys32/$dll.dll" "$src")" in
            same) check_line ok "prefix $dll.dll" "vkd3d-proton, same as $vkd3d_from's" ;;
            missing) check_line info "prefix $dll.dll" "not there yet; the launch copies vkd3d-proton's in" ;;
            wine-builtin) check_line warn "prefix $dll.dll" "Wine builtin (upstream vkd3d: 'no D3D12 device 0x80004002'); the launch replaces it with vkd3d-proton's" ;;
            other)
                what="a different vkd3d-proton build than $vkd3d_from's"
                if [[ "$vkd3d_custom" == "1" && -n "$proton_vkd3d_dir" ]] && cmp -s "$sys32/$dll.dll" "$proton_vkd3d_dir/$dll.dll"; then
                    what="Proton's vkd3d-proton, not VKD3D_DLL_DIR's"
                fi
                check_line warn "prefix $dll.dll" "$what; the launch replaces it" ;;
        esac
    done
    if [[ -n "$dxvk_dxgi" ]]; then
        case "$(dll_state "$sys32/dxgi.dll" "$dxvk_dxgi")" in
            same) check_line ok "prefix dxgi.dll" "DXVK, same as Proton's" ;;
            missing) check_line info "prefix dxgi.dll" "not there yet; the launch copies Proton's DXVK dxgi in" ;;
            wine-builtin) check_line warn "prefix dxgi.dll" "Wine builtin; the launch replaces it with Proton's DXVK dxgi" ;;
            other) check_line warn "prefix dxgi.dll" "a different dxgi than Proton's DXVK; the launch replaces it" ;;
        esac
    fi
    if [[ -n "$vodka_exe" ]]; then
        for dll in d3d12 d3d12core dxgi; do
            if [[ -e "$(dirname "$vodka_exe")/$dll.dll" ]]; then
                check_line warn "app-dir $dll.dll" "a $dll.dll beside vodka.exe is loaded before the prefix's; remove it unless it is the vkd3d-proton/DXVK you want"
            fi
        done
    fi
    if [[ -n "$overrides_warning" ]]; then
        check_line fail "WINEDLLOVERRIDES" "$overrides_warning"
    else
        check_line ok "WINEDLLOVERRIDES" "d3d12 and d3d12core load native (vkd3d-proton)"
    fi

    # d3dcompiler_47: our compute passes (ray tracing structures, indirect
    # argument checks) are compiled with D3DCompile at run time.
    # Wine's builtin (vkd3d-shader) has no RWByteAddressBuffer.Load4, which
    # the ray tracing pool copy pass uses unless LARP_RT_COPY_SRV=1 is active.
    # The launch copies a native one (VODKA_RUNTIME_DIR, then the install)
    # into the prefix.
    vodka_dir="${vodka_exe:+$(dirname "$vodka_exe")}"
    d3dc_size() { stat -Lc %s "$1" 2>/dev/null || echo '?'; }
    if [[ -f "$sys32/d3dcompiler_47.dll" ]] && ! dll_is_wine_builtin "$sys32/d3dcompiler_47.dll"; then
        check_line ok "d3dcompiler_47" "native in prefix ($(d3dc_size "$sys32/d3dcompiler_47.dll") bytes)"
    elif [[ -n "$vodka_dir" && -f "$vodka_dir/d3dcompiler_47.dll" ]] && ! dll_is_wine_builtin "$vodka_dir/d3dcompiler_47.dll"; then
        check_line ok "d3dcompiler_47" "native beside vodka.exe ($(d3dc_size "$vodka_dir/d3dcompiler_47.dll") bytes)"
    elif [[ -n "$native_d3dc" && -f "$native_d3dc" ]] && ! dll_is_wine_builtin "$native_d3dc"; then
        check_line ok "d3dcompiler_47" "native in $(tilde "$(dirname "$native_d3dc")") (launch syncs into prefix; $(d3dc_size "$native_d3dc") bytes)"
    else
        d3dc_state="$(dll_state "$sys32/d3dcompiler_47.dll")"
        if [[ "${LARP_RT_COPY_SRV:-0}" == "1" ]]; then
            check_line info "d3dcompiler_47" "${d3dc_state} in prefix (Wine builtin): LARP_RT_COPY_SRV=1 keeps RDNA2 host RT on; native DLL in $(tilde "$runtime_dir") optional"
        else
            check_line warn "d3dcompiler_47" "${d3dc_state} in prefix (Wine builtin vkd3d-shader): host ray tracing turns off ('a pass of ours does not compile'); place native d3dcompiler_47.dll in $(tilde "$runtime_dir") (README-LINUX-AMD.md)"
        fi
    fi

    # Display, tier, FSR 4, and GPU power state
    if [[ "${LARP_HDR:-0}" == "1" ]]; then
        check_line info "Display" "$display_desc (pass --sdr on Wayland SDR monitors)"
    else
        check_line info "Display" "$display_desc"
    fi
    check_line info "Hardware tier" "$HW_TIER_BANNER"
    check_line info "FSR 4" "$FSR4_BANNER ($amdxc_ovr)"
    if [[ "${LARP_GPU_PERF:-auto}" =~ ^(0|off|no|false)$ ]]; then
        check_line info "GPU power" "LARP_GPU_PERF=${LARP_GPU_PERF}: driver default ('auto') kept"
    elif ! gpu_perf_card; then
        check_line info "GPU power" "no AMD performance level to hold; driver default kept"
    elif gpu_perf_helper; then
        if [[ "$gpu_helper" == direct ]]; then
            check_line ok "GPU power" "'high' DPM during runs ($(tilde "$gpu_level_file") is writable; LARP_GPU_PERF=0 disables)"
        else
            check_line ok "GPU power" "eligible for 'high' DPM during runs (gamemode group + $(tilde "$gpu_helper"); LARP_GPU_PERF=0 disables)"
        fi
    else
        check_line info "GPU power" "driver default 'auto' (install GameMode and join the 'gamemode' group, or make $gpu_level_file writable, to hold 'high' DPM while playing)"
    fi

    # GPU, driver, kernel
    if [[ -n "$amd_card" ]]; then
        vram_total="$(<"$amd_card/mem_info_vram_total")"
        vis_total="$(cat "$amd_card/mem_info_vis_vram_total" 2>/dev/null || echo 0)"
        check_line ok "GPU" "AMD $(cat "$amd_card/device" 2>/dev/null || echo '?'), $((vram_total / 1048576)) MiB VRAM, card budget ${card_budget_mb:-auto} MB"
        if [[ "$vis_total" =~ ^[0-9]+$ ]] && (( vis_total > 0 && vis_total >= vram_total )); then
            check_line ok "ReBAR" "on (CPU sees all $((vis_total / 1048576)) MiB)"
        else
            check_line warn "ReBAR" "off (CPU sees $(( ${vis_total:-0} / 1048576 )) MiB of VRAM): enable Resizable BAR / Above 4G decoding in the firmware for LARP_HEAP_DIRECT"
        fi
    else
        check_line warn "GPU" "no AMD card found in /sys/class/drm (VODKA Linux+AMD targets RADV)"
    fi
    check_line info "Mesa" "$HW_MESA_RAW${VK_DRIVER_FILES:+ (custom ICD $(tilde "$VK_DRIVER_FILES"))}"
    check_line info "kernel" "$(uname -r)"
    if [[ -c /dev/ntsync ]]; then
        if [[ -r /dev/ntsync && -w /dev/ntsync ]]; then
            check_line ok "ntsync" "/dev/ntsync usable"
        else
            check_line warn "ntsync" "/dev/ntsync exists but is not read/writable by you; Wine falls back to fsync"
        fi
    else
        check_line info "ntsync" "no /dev/ntsync (load the ntsync module on kernel 6.14+); Wine uses fsync"
    fi

    # Runtime DLLs
    if [[ -n "${LARP_FSR_PATH:-}" ]]; then
        fsr_linux_dir="${fsr_dir:-$runtime_dir/fsr}"
        if [[ "$LARP_FSR_PATH" == Z:* ]]; then
            fsr_linux_dir="${LARP_FSR_PATH#Z:}"
            fsr_linux_dir="${fsr_linux_dir//\\//}"
        fi
        missing_fsr=()
        for ffx_dll in amd_fidelityfx_loader_dx12.dll amd_fidelityfx_upscaler_dx12.dll amd_fidelityfx_framegeneration_dx12.dll; do
            [[ -f "$fsr_linux_dir/$ffx_dll" ]] || missing_fsr+=("$ffx_dll")
        done
        if (( ${#missing_fsr[@]} == 0 )); then
            check_line ok "FSR runtime" "3 FidelityFX DLLs verified in $(tilde "$fsr_linux_dir")"
        else
            check_line warn "FSR runtime" "missing in $(tilde "$fsr_linux_dir"): ${missing_fsr[*]} (run ./scripts/get-runtimes-linux.sh)"
        fi
    else
        check_line warn "FSR runtime" "no fsr/ folder in $(tilde "$runtime_dir") (VODKA_RUNTIME_DIR) or $(tilde "$root"): run ./scripts/get-runtimes-linux.sh"
    fi
    if [[ "$check_failures" -gt 0 ]]; then
        echo "==> $check_failures problem(s), $check_warnings warning(s): fix the [FAIL] lines before launching."
        exit 1
    fi
    echo "==> Ready ($check_warnings warning(s)). The launch syncs vkd3d-proton/DXVK into the prefix when they differ."
    exit 0
fi

if [[ "$mode" == "print-env" ]]; then
    env | grep -E '^(WINE|STEAM_COMPAT_|VKD3D_|DXVK_|RADV_|radv_|MESA_|AMD_|VK_|LARP_|GLIBC_TUNABLES=|LD_LIBRARY_PATH=|PROTON_|SDL_|DISABLE_LSFG|MANGOHUD|WAYLANDDRV_|FSR4_|MLFG_|DXIL_SPIRV_CONFIG=)' | LC_ALL=C sort
    printf 'COMMAND='
    printf '%q ' "${launch_prefix[@]}" "${wine_wrapper[@]}" "$wine_bin" "$vodka_exe" run "$game_win" --execute --console "$LARP_CONSOLE" "${budget_args[@]}" "${extra_args[@]}"
    printf '\n'
    exit 0
fi

# ---- Launch: bring the prefix to what this launch needs ----
mkdir -p "$WINEPREFIX"
if [[ ! -f "$WINEPREFIX/system.reg" ]]; then
    echo "==> Creating the Wine prefix (first run, takes a minute)"
    WINEDLLOVERRIDES="mscoree=;mshtml=;winemenubuilder.exe=d" "${wine_wrapper[@]}" "$wine_bin" wineboot -u >/dev/null 2>&1 || true
    "${wine_wrapper[@]}" "$WINESERVER" -w >/dev/null 2>&1 || true
fi
# Copies `src` over the prefix's `dst` when they differ. Written beside it
# first and renamed, so a symlink there (into a Proton install) is
# replaced, never written through.
sync_dll() {
    local src="$1" dst="$2" from="$3"
    if cmp -s "$src" "$dst"; then
        return 0
    fi
    mkdir -p "$(dirname "$dst")"
    cp -f "$src" "$dst.vodka-new"
    chmod u+w "$dst.vodka-new"
    mv -f "$dst.vodka-new" "$dst"
    echo "    Prefix:      $(basename "$dst") <- $from"
}
sync_dll "$vkd3d_d3d12" "$sys32/d3d12.dll" "vkd3d-proton ($vkd3d_from)"
sync_dll "$vkd3d_d3d12core" "$sys32/d3d12core.dll" "vkd3d-proton ($vkd3d_from)"
if [[ -n "$dxvk_dxgi" ]]; then
    sync_dll "$dxvk_dxgi" "$sys32/dxgi.dll" "DXVK (${proton_label:-Proton})"
fi
# GE-Proton's wined3d.dll / builtin d3dcompiler_47.dll import libvkd3d-*.dll,
# which raw `wineboot -u` does not copy into a fresh prefix (causing Wine exit 53 /
# STATUS_DLL_NOT_FOUND). Sync them from Proton's vkd3d or default_pfx folder.
for vkd_dll in libvkd3d-1.dll libvkd3d-shader-1.dll libvkd3d-utils-1.dll; do
    for vkd_src in \
        "$PROTON_DIR/files/lib/vkd3d/x86_64-windows/$vkd_dll" \
        "$PROTON_DIR/files/share/default_pfx/drive_c/windows/system32/$vkd_dll"; do
        if [[ -f "$vkd_src" ]]; then
            sync_dll "$vkd_src" "$sys32/$vkd_dll" "vkd3d (${proton_label:-Proton})"
            break
        fi
    done
done
# If a native d3dcompiler_47.dll is placed in VODKA_RUNTIME_DIR (or packaged
# beside vodka.exe), install it into the prefix so host ray tracing stays
# enabled on fresh prefixes.
if [[ -n "$native_d3dc" && -f "$native_d3dc" ]] && ! dll_is_wine_builtin "$native_d3dc"; then
    sync_dll "$native_d3dc" "$sys32/d3dcompiler_47.dll" "native runtime ($(dirname "$native_d3dc"))"
fi

echo "==> Launching VODKA Linux+AMD ($LARP_RESOLUTION)"
echo "    Exe:         $vodka_exe"
echo "    Wine:        $wine_bin"
echo "    Proton:      $proton_desc"
echo "    Display:     $display_desc"
echo "    Mesa ICD:    ${VK_DRIVER_FILES:-system} (RADV_DEBUG=${RADV_DEBUG:-default})"
echo "    vkd3d:       vkd3d-proton $vkd3d_version from $vkd3d_from ($VKD3D_CONFIG)"
echo "    $HW_TIER_BANNER"
echo "    FSR 4:       $FSR4_BANNER ($amdxc_ovr)"
echo "    Card budget: ${card_budget_mb:-auto} MB | Async compute: $LARP_ASYNC_COMPUTE | Mip bias: $LARP_MIP_BIAS | RT fast trace: $LARP_RT_FAST_TRACE"
echo "    OS Stack:    prefix='${launch_prefix[*]:-none}' | CPU governor=${cpu_gov:-unknown}"
gpu_perf_raise
if [[ -n "$gpu_perf_note" ]]; then
    echo "    GPU power:   $gpu_perf_note"
fi
if [[ -n "$proton_warning" ]]; then
    echo "    Warning:     $proton_warning"
fi
if [[ -n "$overrides_warning" ]]; then
    echo "warning: $overrides_warning" >&2
fi
has_native_d3dc=0
if [[ -f "$sys32/d3dcompiler_47.dll" ]] && ! dll_is_wine_builtin "$sys32/d3dcompiler_47.dll"; then
    has_native_d3dc=1
elif [[ -n "$vodka_exe" && -f "$(dirname "$vodka_exe")/d3dcompiler_47.dll" ]] && ! dll_is_wine_builtin "$(dirname "$vodka_exe")/d3dcompiler_47.dll"; then
    has_native_d3dc=1
fi
if (( has_native_d3dc == 0 )); then
    if [[ "${LARP_RT_COPY_SRV:-0}" == "1" ]]; then
        echo "    Note:        d3dcompiler_47 is Wine's builtin (LARP_RT_COPY_SRV=1 keeps RDNA2 host RT on; native DLL in $(tilde "$runtime_dir") optional)"
    else
        echo "    Warning:     d3dcompiler_47 is Wine's builtin: host ray tracing turns off; see README-LINUX-AMD.md (Troubleshooting) for a native one"
    fi
fi
if [[ "$cpu_gov" == "powersave" ]] && ! grep -q "amd-pstate-epp" /sys/devices/system/cpu/cpu0/cpufreq/scaling_driver 2>/dev/null; then
    echo "    Tip: CPU governor is 'powersave'; add your user to the 'gamemode' group for max 1%/0.1% lows."
fi
if [[ "${LARP_GAMEMODE:-1}" != "0" ]] && command -v gamemoderun >/dev/null 2>&1 && [[ ! -e /usr/lib32/libgamemodeauto.so.0 && ! -e /usr/lib/libgamemodeauto.so.0 ]]; then
    echo "    Tip: install 32-bit gamemode ('lib32-gamemode' on Arch, 'gamemode.i686' on Fedora) to silence 32-bit Wine LD_PRELOAD warnings."
fi
echo "    Log:         $log_file"
if [[ "${MANGOHUD_CONFIGFILE:-}" == "$cache_root/mangohud.conf" ]]; then
    echo "    MangoHud:    per-frame log $([[ -n "$record_flag" ]] && echo "running from the start" || echo "on Shift_L+F2") in $(tilde "$cache_root/mangohud-logs") (Lab form: ${LARP_PORTWATCH_CMD:-$root/scripts/portwatch_log.py} form LOG.csv)"
fi

{
    printf '%s\n' "$FSR4_LOG_HEADER"
    printf '%s\n' "$HW_TIER_BANNER"
} > "$log_file"
exec "${launch_prefix[@]}" "${wine_wrapper[@]}" "$wine_bin" "$vodka_exe" run "$game_win" --execute --console "$LARP_CONSOLE" "${budget_args[@]}" "${extra_args[@]}" >>"$log_file" 2>&1
