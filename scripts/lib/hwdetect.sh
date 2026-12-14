#!/usr/bin/env bash
# Hardware detection, tier defaults, and Proton discovery for RadeonVI (WP-C).
# Sourced by scripts/run-linux.sh.

# Known AMD APU PCI device IDs (lowercase, without 0x).
# Note: 164e (Raphael desktop iGPU) is explicitly marked APU and NOT treated as RDNA2 dGPU.
_hw_is_known_apu_did() {
    case "${1,,}" in
        163f|1435|1681|15bf|15c8|1900|164e|150e|1586) return 0 ;;
        *) return 1 ;;
    esac
}

_hw_gen_from_gc() {
    local gc="$1"
    case "$gc" in
        12.*) echo "rdna4" ;;
        11.5.*) echo "rdna3.5" ;;
        11.*) echo "rdna3" ;;
        10.3.*) echo "rdna2" ;;
        *) echo "unknown" ;;
    esac
}

_hw_clamp() {
    local val="$1" lo="$2" hi="$3"
    if (( val < lo )); then
        echo "$lo"
    elif (( val > hi )); then
        echo "$hi"
    else
        echo "$val"
    fi
}

_hw_mesa_version() {
    if [[ -n "${HW_MESA_VERSION:-}" ]]; then
        printf '%s\n' "$HW_MESA_VERSION"
        return 0
    fi
    local v=""
    if command -v vulkaninfo >/dev/null 2>&1; then
        v="$(timeout 15 vulkaninfo --summary 2>/dev/null | awk -F'= ' '/driverName/ { d = $2 } /driverInfo/ && d ~ /radv/ { print $2; exit }' || true)"
    fi
    if [[ -z "$v" ]] && command -v pacman >/dev/null 2>&1; then
        v="$(pacman -Q vulkan-radeon 2>/dev/null | awk '{ print "vulkan-radeon " $2 }' || true)"
    fi
    if [[ -z "$v" ]] && command -v dpkg-query >/dev/null 2>&1; then
        v="$(dpkg-query -W -f='mesa-vulkan-drivers ${Version}' mesa-vulkan-drivers 2>/dev/null || true)"
    fi
    if [[ -z "$v" ]] && command -v rpm >/dev/null 2>&1; then
        v="$(rpm -q --qf 'mesa-vulkan-drivers %{VERSION}' mesa-vulkan-drivers 2>/dev/null || true)"
    fi
    printf '%s\n' "${v:-unknown}"
}

_hw_mesa_ge_26_3() {
    local raw="$1"
    if [[ "$raw" =~ ([0-9]+)\.([0-9]+) ]]; then
        local maj="${BASH_REMATCH[1]}" min="${BASH_REMATCH[2]}"
        if (( maj > 26 || (maj == 26 && min >= 3) )); then
            return 0
        fi
    fi
    return 1
}

hw_detect() {
    local drm_root="${HW_SYS_DRM_ROOT:-/sys/class/drm}"
    local meminfo_path="${HW_PROC_MEMINFO:-/proc/meminfo}"

    HW_GPU_DEV=""
    HW_GPU_PCI=""
    HW_GPU_VENDOR=""
    HW_GPU_DID=""
    HW_GPU_GC="${LARP_GPU_GC:-unknown}"
    HW_GPU_GEN="unknown"
    HW_GPU_IS_APU=0
    HW_GPU_VRAM_MB=0
    HW_GPU_VIS_VRAM_MB=0
    HW_GPU_REBAR=0

    local best_score=-1
    local dev vendor did raw_did vram_bytes vis_bytes vram_mb vis_mb is_apu pci_slot real_path depth score
    for dev in "$drm_root"/card*/device; do
        [[ -d "$dev" ]] || continue
        [[ -r "$dev/vendor" ]] || continue
        vendor="$(<"$dev/vendor")"
        [[ "$vendor" == "0x1002" ]] || continue

        # Optional PCI override (e.g. 0000:03:00.0 or 03:00.0)
        real_path="$(readlink -f "$dev" 2>/dev/null || printf '%s' "$dev")"
        pci_slot="$(basename "$real_path")"
        if [[ -n "${LARP_GPU_PCI:-}" ]]; then
            local want="${LARP_GPU_PCI#0000:}"
            if [[ "$pci_slot" != "$LARP_GPU_PCI" && "${pci_slot#0000:}" != "$want" ]]; then
                continue
            fi
        fi

        raw_did="$(cat "$dev/device" 2>/dev/null || echo "")"
        did="${raw_did#0x}"
        did="${did,,}"

        vram_bytes="$(cat "$dev/mem_info_vram_total" 2>/dev/null || echo 0)"
        vis_bytes="$(cat "$dev/mem_info_vis_vram_total" 2>/dev/null || echo 0)"
        [[ "$vram_bytes" =~ ^[0-9]+$ ]] || vram_bytes=0
        [[ "$vis_bytes" =~ ^[0-9]+$ ]] || vis_bytes=0
        vram_mb=$((vram_bytes / 1048576))
        vis_mb=$((vis_bytes / 1048576))

        # GC version from ip_discovery
        local gc_dir="$dev/ip_discovery/die/0/GC/0"
        local gc="unknown"
        if [[ -r "$gc_dir/major" && -r "$gc_dir/minor" ]]; then
            local g_maj g_min g_rev
            g_maj="$(<"$gc_dir/major")"
            g_min="$(<"$gc_dir/minor")"
            g_rev="$(cat "$gc_dir/revision" 2>/dev/null || echo 0)"
            gc="${g_maj}.${g_min}.${g_rev}"
        fi
        [[ -n "${LARP_GPU_GC:-}" ]] && gc="$LARP_GPU_GC"

        # APU detection: GC/PCI-ID table + PCI-depth fallback
        is_apu=0
        if _hw_is_known_apu_did "$did"; then
            is_apu=1
        elif [[ "$gc" == 11.5.* ]]; then
            is_apu=1
        else
            # PCI-depth fallback: root-complex integrated GPUs sit at shallow PCI depth (<=2 hops after pci0000:00)
            local rel="${real_path#*/pci0000:00/}"
            if [[ "$rel" != "$real_path" ]]; then
                depth="$(awk -F'/' '{ print NF }' <<<"$rel")"
                if (( depth <= 2 && vram_mb <= 4096 )); then
                    is_apu=1
                fi
            fi
        fi

        # Prefer dGPU over APU, and largest VRAM within each class
        score=$vram_mb
        if (( is_apu == 0 )); then
            score=$((score + 100000000))
        fi

        if (( score > best_score )); then
            best_score="$score"
            HW_GPU_DEV="$dev"
            HW_GPU_PCI="$pci_slot"
            HW_GPU_VENDOR="$vendor"
            HW_GPU_DID="$did"
            HW_GPU_GC="$gc"
            HW_GPU_IS_APU="$is_apu"
            HW_GPU_VRAM_MB="$vram_mb"
            HW_GPU_VIS_VRAM_MB="$vis_mb"
        fi
    done

    if [[ -n "$HW_GPU_DEV" ]]; then
        if (( HW_GPU_VIS_VRAM_MB > 0 && HW_GPU_VIS_VRAM_MB >= HW_GPU_VRAM_MB )); then
            HW_GPU_REBAR=1
        fi
        if [[ "$HW_GPU_DID" == "164e" ]]; then
            # Do not treat 0x164e Raphael iGPU as RDNA2 dGPU
            HW_GPU_GEN="igpu"
        else
            HW_GPU_GEN="$(_hw_gen_from_gc "$HW_GPU_GC")"
        fi
        if [[ -n "$HW_GPU_DID" ]]; then
            export MESA_VK_DEVICE_SELECT="${MESA_VK_DEVICE_SELECT:-1002:${HW_GPU_DID}}"
        fi
    fi

    # System RAM (MiB)
    HW_RAM_MB=0
    if [[ -r "$meminfo_path" ]]; then
        local kb
        kb="$(awk '/^MemTotal:/ { print $2; exit }' "$meminfo_path" 2>/dev/null || echo 0)"
        [[ "$kb" =~ ^[0-9]+$ ]] && HW_RAM_MB=$((kb / 1024))
    fi

    # CPU cores
    HW_NPROC="${HW_NPROC_OVERRIDE:-$(nproc 2>/dev/null || echo 4)}"

    # Mesa
    HW_MESA_RAW="$(_hw_mesa_version)"
    HW_MESA_SHORT="unknown"
    if [[ "$HW_MESA_RAW" =~ ([0-9]+\.[0-9]+(\.[0-9]+)?) ]]; then
        HW_MESA_SHORT="${BASH_REMATCH[1]}"
    fi

    # OS, Flatpak, gamescope, handheld
    HW_OS="linux"
    if [[ -r /etc/os-release ]]; then
        if grep -qiE '^(ID|ID_LIKE)=.*steamos' /etc/os-release 2>/dev/null; then
            HW_OS="steamos"
        fi
    fi
    if [[ -e /run/ostree-booted ]]; then
        HW_OS="${HW_OS}+ostree"
    fi
    HW_FLATPAK=0
    [[ -f /.flatpak-info ]] && HW_FLATPAK=1

    HW_GAMESCOPE=0
    if [[ -n "${GAMESCOPE_WAYLAND_DISPLAY:-}" || "${XDG_CURRENT_DESKTOP:-}" == "gamescope" ]]; then
        HW_GAMESCOPE=1
    fi

    HW_HANDHELD=0
    local product_name=""
    if [[ -r /sys/devices/virtual/dmi/id/product_name ]]; then
        product_name="$(</sys/devices/virtual/dmi/id/product_name)"
    fi
    if [[ "$HW_OS" == steamos* ]] || [[ "$product_name" =~ (Jupiter|Galileo|ROG\ Ally|Legion\ Go|Claw) ]]; then
        HW_HANDHELD=1
    fi

    # Tier assignment
    if [[ -n "${LARP_HW_TIER:-}" ]]; then
        case "${LARP_HW_TIER,,}" in
            t1|t2|t3) HW_TIER="${LARP_HW_TIER,,}" ;;
            *) HW_TIER="t2" ;;
        esac
    elif (( HW_GPU_IS_APU == 1 )) || [[ -z "$HW_GPU_DEV" ]]; then
        HW_TIER="t3"
    elif (( HW_GPU_VRAM_MB >= 15360 && HW_RAM_MB >= 24576 )); then
        HW_TIER="t1"
    else
        HW_TIER="t2"
    fi
    export LARP_HW_TIER="$HW_TIER"

    local kind="dGPU"
    (( HW_GPU_IS_APU == 1 )) && kind="APU"
    [[ -z "$HW_GPU_DEV" ]] && kind="none"

    HW_TIER_BANNER="Tier: ${HW_TIER} ${HW_GPU_GEN} gc=${HW_GPU_GC} ${kind} vram=${HW_GPU_VRAM_MB} rebar=${HW_GPU_REBAR} ram=${HW_RAM_MB} mesa=${HW_MESA_SHORT} os=${HW_OS} flatpak=${HW_FLATPAK} gamescope=${HW_GAMESCOPE}"

    export HW_GPU_DEV HW_GPU_PCI HW_GPU_VENDOR HW_GPU_DID HW_GPU_GC HW_GPU_GEN
    export HW_GPU_IS_APU HW_GPU_VRAM_MB HW_GPU_VIS_VRAM_MB HW_GPU_REBAR
    export HW_RAM_MB HW_NPROC HW_MESA_RAW HW_MESA_SHORT HW_OS HW_FLATPAK HW_GAMESCOPE HW_HANDHELD
    export HW_TIER HW_TIER_BANNER
}

hw_apply_defaults() {
    # Card budget
    if [[ -z "${LARP_CARD_BUDGET_MB:-}" ]]; then
        if [[ "$HW_TIER" == "t1" || "$HW_TIER" == "t2" ]]; then
            if (( HW_GPU_VRAM_MB > 2048 )); then
                local headroom
                headroom="$(_hw_clamp $((HW_GPU_VRAM_MB / 10)) 1024 2048)"
                export LARP_CARD_BUDGET_MB=$((HW_GPU_VRAM_MB - headroom))
            fi
        else
            # T3 APU: min(system, MemTotal + carve - 12288), floor 6144
            local t3_budget=$((HW_RAM_MB + HW_GPU_VRAM_MB - 12288))
            (( t3_budget < 6144 )) && t3_budget=6144
            export LARP_CARD_BUDGET_MB="$t3_budget"
        fi
    fi

    case "$HW_TIER" in
        t1)
            export LARP_STREAM_THIN="${LARP_STREAM_THIN:-off}"
            # KEPT_MIPS_MB, ALIAS_SHARE, TEX_BLOCK_MB, WINDOW_MAPPED_MB, PIPELINE_WORKERS, IN_WORLD_PIPELINE_WORKERS: unset
            if [[ -z "${LARP_DSTORAGE_WORKERS:-}" ]]; then
                if (( HW_NPROC >= 16 && HW_RAM_MB >= 31744 )); then
                    export LARP_DSTORAGE_WORKERS=10
                fi
            fi
            if [[ -z "${LARP_RT_FAST_TRACE:-}" ]]; then
                if [[ "$HW_GPU_GEN" == "rdna2" ]]; then
                    export LARP_RT_FAST_TRACE="all"
                else
                    export LARP_RT_FAST_TRACE="top"
                fi
            fi
            if [[ -z "${radv_disable_dcc_stores:-}" && "$HW_GPU_GEN" == "rdna2" ]]; then
                export radv_disable_dcc_stores=true
            fi
            export LARP_RESOLUTION="${LARP_RESOLUTION:-3840x2160}"
            export MESA_SHADER_CACHE_MAX_SIZE="${MESA_SHADER_CACHE_MAX_SIZE:-32G}"
            ;;
        t2)
            export LARP_STREAM_THIN="${LARP_STREAM_THIN:-pool}"
            export LARP_KEPT_MIPS_MB="${LARP_KEPT_MIPS_MB:-256}"
            export LARP_ALIAS_SHARE="${LARP_ALIAS_SHARE:-1}"
            export LARP_TEX_BLOCK_MB="${LARP_TEX_BLOCK_MB:-32}"
            export LARP_WINDOW_MAPPED_MB="${LARP_WINDOW_MAPPED_MB:-1024}"
            export LARP_RT_FAST_TRACE="${LARP_RT_FAST_TRACE:-top}"
            export radv_disable_dcc_stores="${radv_disable_dcc_stores:-true}"
            export LARP_RESOLUTION="${LARP_RESOLUTION:-2560x1440}"
            export MESA_SHADER_CACHE_MAX_SIZE="${MESA_SHADER_CACHE_MAX_SIZE:-32G}"
            ;;
        t3)
            export LARP_STREAM_THIN="${LARP_STREAM_THIN:-on}"
            export LARP_KEPT_MIPS_MB="${LARP_KEPT_MIPS_MB:-128}"
            export LARP_ALIAS_SHARE="${LARP_ALIAS_SHARE:-1}"
            export LARP_TEX_BLOCK_MB="${LARP_TEX_BLOCK_MB:-32}"
            export LARP_WINDOW_MAPPED_MB="${LARP_WINDOW_MAPPED_MB:-512}"
            export LARP_DSTORAGE_WORKERS="${LARP_DSTORAGE_WORKERS:-4}"
            export LARP_IN_WORLD_PIPELINE_WORKERS="${LARP_IN_WORLD_PIPELINE_WORKERS:-1}"
            export LARP_RT_FAST_TRACE="${LARP_RT_FAST_TRACE:-top}"
            if [[ -z "${LARP_RESOLUTION:-}" ]]; then
                if (( HW_HANDHELD == 1 )); then
                    export LARP_RESOLUTION="1280x800"
                else
                    export LARP_RESOLUTION="1920x1080"
                fi
            fi
            export MESA_SHADER_CACHE_MAX_SIZE="${MESA_SHADER_CACHE_MAX_SIZE:-16G}"
            if (( HW_HANDHELD == 1 )) && [[ -z "${LARP_GAMEMODE:-}" ]]; then
                export LARP_GAMEMODE=0
            fi
            ;;
    esac

    # LARP_DSTORAGE_CACHE_GB = min(64, free/4)
    if [[ -z "${LARP_DSTORAGE_CACHE_GB:-}" ]]; then
        local check_dir="${XDG_CACHE_HOME:-$HOME/.cache}"
        [[ -d "$check_dir" ]] || check_dir="$HOME"
        local free_gb
        free_gb="$(df -BG --output=avail "$check_dir" 2>/dev/null | awk 'NR==2 { gsub(/[^0-9]/, "", $1); print $1 }' || echo 0)"
        if [[ "$free_gb" =~ ^[0-9]+$ ]] && (( free_gb > 0 )); then
            local ds_gb=$((free_gb / 4))
            (( ds_gb < 1 )) && ds_gb=1
            (( ds_gb > 64 )) && ds_gb=64
            export LARP_DSTORAGE_CACHE_GB="$ds_gb"
        fi
    fi

    # Architecture modifiers (do NOT apply RDNA2 dGPU modifiers to 0x164e Raphael iGPU)
    if [[ "$HW_GPU_GEN" == "rdna2" && "$HW_GPU_DID" != "164e" && "$HW_GPU_IS_APU" == "0" ]]; then
        export LARP_RT_COPY_SRV="${LARP_RT_COPY_SRV:-1}"
        if _hw_mesa_ge_26_3 "$HW_MESA_SHORT"; then
            export LARP_BARRIER_PFP_SYNC="${LARP_BARRIER_PFP_SYNC:-1}"
        fi
    fi
}

_hw_proton_name() {
    local name=""
    if [[ -r "$1/version" ]]; then
        name="$(awk 'NR == 1 { print $NF }' "$1/version" 2>/dev/null || true)"
    fi
    printf '%s\n' "${name:-$(basename "$1")}"
}

hw_find_proton() {
    # Discovers Proton: newest GE-Proton >= 11-16 (sort -Vr), then Proton - Experimental,
    # then newest other compatibility tool. Searches user Steam, Flatpak Steam, system,
    # and libraryfolders.vdf.
    local -a roots=(
        "${XDG_DATA_HOME:-$HOME/.local/share}/Steam/compatibilitytools.d"
        "$HOME/.local/share/Steam/compatibilitytools.d"
        "$HOME/.steam/root/compatibilitytools.d"
        "$HOME/.steam/steam/compatibilitytools.d"
        "$HOME/.var/app/com.valvesoftware.Steam/.local/share/Steam/compatibilitytools.d"
        "/usr/share/steam/compatibilitytools.d"
    )
    local -a steamapps_roots=(
        "${XDG_DATA_HOME:-$HOME/.local/share}/Steam/steamapps"
        "$HOME/.steam/root/steamapps"
        "$HOME/.var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps"
    )

    # Parse libraryfolders.vdf for additional steamapps / compatibilitytools.d roots
    local vdf
    for vdf in \
        "${XDG_DATA_HOME:-$HOME/.local/share}/Steam/steamapps/libraryfolders.vdf" \
        "$HOME/.steam/root/steamapps/libraryfolders.vdf" \
        "$HOME/.var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/libraryfolders.vdf"; do
        if [[ -r "$vdf" ]]; then
            local lib_path
            while IFS= read -r lib_path; do
                [[ -d "$lib_path/steamapps" ]] && steamapps_roots+=("$lib_path/steamapps")
                [[ -d "$lib_path/compatibilitytools.d" ]] && roots+=("$lib_path/compatibilitytools.d")
            done < <(awk -F'"' '/"path"/ { print $4 }' "$vdf" 2>/dev/null || true)
        fi
    done

    # Compatibility tools Steam is told about through the environment (NixOS
    # programs.steam.extraCompatPackages): each entry is a tool folder itself
    # or a folder of them.
    local -a cands=()
    local tools cand real name
    local -a extras=()
    local extra
    IFS=: read -r -a extras <<<"${STEAM_EXTRA_COMPAT_TOOLS_PATHS:-}"
    for extra in "${extras[@]}"; do
        [[ -n "$extra" ]] || continue
        if [[ -x "$extra/files/bin/wine" ]]; then
            cands+=("$extra")
        else
            roots+=("$extra")
        fi
    done
    for tools in "${roots[@]}"; do
        [[ -d "$tools" ]] || continue
        cands+=("$tools"/*)
    done

    local -A seen=()
    local -a ge_list=() other_list=()
    for cand in "${cands[@]}"; do
        [[ -x "$cand/files/bin/wine" ]] || continue
        real="$(readlink -f "$cand" 2>/dev/null || printf '%s' "$cand")"
        [[ -n "${seen[$real]:-}" ]] && continue
        seen[$real]=1
        name="$(_hw_proton_name "$cand")"
        if [[ "$name" == GE-Proton* ]]; then
            # Skip GE-Proton11 builds older than 11-16
            if [[ "$name" =~ ^GE-Proton11-([0-9]+) ]] && (( BASH_REMATCH[1] < 16 )); then
                continue
            fi
            ge_list+=("$name"$'\t'"$cand")
        else
            other_list+=("$name"$'\t'"$cand")
        fi
    done

    if [[ ${#ge_list[@]} -gt 0 ]]; then
        printf '%s\n' "${ge_list[@]}" | sort -t $'\t' -k1,1Vr | head -n 1 | cut -f 2-
        return 0
    fi

    for tools in "${steamapps_roots[@]}"; do
        cand="$tools/common/Proton - Experimental"
        if [[ -x "$cand/files/bin/wine" ]]; then
            printf '%s\n' "$cand"
            return 0
        fi
    done

    if [[ ${#other_list[@]} -gt 0 ]]; then
        printf '%s\n' "${other_list[@]}" | sort -t $'\t' -k1,1Vr | head -n 1 | cut -f 2-
        return 0
    fi
    return 1
}

# The size of the display the game opens on, WxH: the primary output's
# current mode, else the first connected output's, from xrandr (Xwayland's
# outputs under Wayland). Prints nothing when there is no xrandr or display.
hw_display_size() {
    # Candidates in order ($1, e.g. Proton's own, then the system's); the
    # first that reports a size wins, since one may not run outside its runtime.
    local xrandr_bin size
    for xrandr_bin in "${1:-}" "$(command -v xrandr 2>/dev/null || true)"; do
        [[ -n "$xrandr_bin" && -x "$xrandr_bin" ]] || continue
        size="$("$xrandr_bin" --current 2>/dev/null | awk '
            $2 == "connected" {
                for (i = 3; i <= NF; i++) {
                    if ($i ~ /^[0-9]+x[0-9]+\+/) {
                        split($i, g, "+")
                        if ($3 == "primary") { primary = g[1] } else if (first == "") { first = g[1] }
                        break
                    }
                }
            }
            END { size = primary != "" ? primary : first; if (size == "") exit 1; print size }')" || continue
        printf '%s\n' "$size"
        return 0
    done
    return 1
}

# The output size to use instead of a tier default ($2) larger than the
# display ($1): the largest supported size ($3, one WxH a line) that fits the
# display. Prints $2 when it already fits, and nothing when no size fits.
hw_fit_resolution() {
    local display="$1" want="$2" sizes="$3"
    local dw="${display%x*}" dh="${display#*x}" ww="${want%x*}" wh="${want#*x}"
    [[ "$dw$dh$ww$wh" =~ ^[0-9]+$ ]] || return 1
    if (( ww <= dw && wh <= dh )); then
        printf '%s\n' "$want"
        return 0
    fi
    awk -F x -v dw="$dw" -v dh="$dh" '
        $1 ~ /^[0-9]+$/ && $2 ~ /^[0-9]+$/ && $1 <= dw && $2 <= dh && $1 * $2 > best { best = $1 * $2; size = $0 }
        END { if (size == "") exit 1; print size }' "$sizes"
}
