#!/usr/bin/env bash
# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Andbal23
#
# Package a built Linux engine for RadeonVI Launcher release installs.
#
#   scripts/package-engine.sh [--tag vX.Y.Z] [--out DIR] [--build] [--no-xz]
#                             [--mesa-min X.Y] [--vkd3d-min X.Y] [--proton-hint NAME]
#                             [--allow-dirty] [--allow-untagged]
#
# Produces in DIR (default dist/engine):
#   RadeonVI-engine-linux-x86_64-<tag>.tar.zst   (and .tar.xz unless --no-xz)
#   SHA256SUMS
#
# The tar keeps the layout run-linux.sh expects, rooted at the engine dir:
#   vodka.exe                       ($root/vodka.exe is run-linux.sh's first candidate)
#   shader-replace/**               next to vodka.exe (shader_replace.rs folder())
#   scripts/run-linux.sh, scripts/auto-bench.py, scripts/verify-log.sh,
#   scripts/get-runtimes-linux.sh
#   docs/ultrawide-amd.md, docs/ultrawide-rdna2-073.md
#   config/mangohud.conf
#   LICENSE, README-LINUX-AMD.md, CHANGELOG.md, licenses/*
#   ENGINE_MANIFEST.json            {schema, tag, commit, built_at, requires, files{path: sha256}}
#
# Only the files above are packed (an explicit list): linux.env, logs, saves
# and anything else in the tree never enter the bundle.
#
# This script never publishes. It prints the gh command for the maintainer.
set -euo pipefail

root="$(cd "$(dirname "$(readlink -f "$0")")/.." && pwd)"
cd "$root"

tag=""
out="$root/dist/engine"
do_build=0
want_xz=1
# Minimum versions the launcher's readiness checks enforce. Empty = not enforced.
mesa_min=""
vkd3d_min=""
proton_hint="GE-Proton11-17"  # the Proton build the Linux fork is tested with
allow_dirty=0
allow_untagged=0
publish_repo="Andbal23/RadeonVI"

die() { printf 'package-engine: %s\n' "$*" >&2; exit 1; }
log() { printf '==> %s\n' "$*"; }

while [[ $# -gt 0 ]]; do
    case "$1" in
        --tag) tag="${2:?--tag needs a value}"; shift 2 ;;
        --out) out="${2:?--out needs a value}"; shift 2 ;;
        --build) do_build=1; shift ;;
        --no-xz) want_xz=0; shift ;;
        --mesa-min) mesa_min="${2:?}"; shift 2 ;;
        --vkd3d-min) vkd3d_min="${2:?}"; shift 2 ;;
        --proton-hint) proton_hint="${2:?}"; shift 2 ;;
        --allow-dirty) allow_dirty=1; shift ;;
        --allow-untagged) allow_untagged=1; shift ;;
        -h|--help) sed -n '5,26p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
        *) die "unknown argument: $1 (see --help)" ;;
    esac
done

for tool in git tar zstd sha256sum python3; do
    command -v "$tool" >/dev/null || die "$tool is required"
done
[[ "$want_xz" == 0 ]] || command -v xz >/dev/null || die "xz is required (or pass --no-xz)"

# ------------------------------------------------------------- the tree
git rev-parse --is-inside-work-tree >/dev/null 2>&1 || die "$root is not a git checkout"
[[ -z "$(git ls-files -u)" ]] || die "the tree has unresolved merge conflicts"
if [[ "$allow_dirty" != 1 && -n "$(git status --porcelain --untracked-files=no)" ]]; then
    die "tracked files have local changes (commit them, or pass --allow-dirty for a test bundle)"
fi
commit="$(git rev-parse HEAD)"
short="$(git rev-parse --short=12 HEAD)"
if [[ -z "$tag" ]]; then
    tag="$(git describe --tags --exact-match 2>/dev/null || true)"
    [[ -n "$tag" ]] || die "HEAD is not tagged; pass --tag (and --allow-untagged for a test bundle)"
elif [[ "$allow_untagged" != 1 ]]; then
    head_tag="$(git describe --tags --exact-match 2>/dev/null || true)"
    [[ "$head_tag" == "$tag" ]] || die "HEAD is not tagged $tag (tag it first, or pass --allow-untagged)"
fi
[[ "$tag" =~ ^[A-Za-z0-9][A-Za-z0-9._+-]{0,63}$ ]] || die "invalid tag '$tag'"

# ---------------------------------------------------------------- build
if [[ "$do_build" == 1 ]]; then
    log "Building (scripts/build-linux.sh)"
    bash scripts/build-linux.sh
fi

target_dir="${CARGO_TARGET_DIR:-$root/target}"
exe="$target_dir/x86_64-pc-windows-msvc/release/vodka.exe"
shaders="$root/target/shader-replace"  # build.rs writes here, independent of CARGO_TARGET_DIR
[[ -f "$exe" ]] || die "$exe is missing (run scripts/build-linux.sh or pass --build)"
[[ -d "$shaders" ]] || die "$shaders is missing (run scripts/build-linux.sh or pass --build)"
# build-linux.sh embeds VODKA_BUILD_ID=<short sha>-rdna2: the exe must be from HEAD.
if ! grep -a -q -F "$short" "$exe"; then
    [[ "$allow_dirty" == 1 ]] || die "vodka.exe was not built from HEAD ($short); rebuild or pass --build"
    echo "warning: vodka.exe does not carry build id $short (test bundle)" >&2
fi

# Replacement shaders: the strict name pattern, minus RETIRED_ALL entries.
name_re='^[0-9a-f]{16}\.(compute|pixel|vertex|mesh)\.(dxil|views|interface)$'
retired="$(sed -n '/^const RETIRED_ALL: &\[&str\] = &\[/,/^\];/p' crates/larp-gpu/src/shader_replace.rs 2>/dev/null \
    | sed 's,//.*$,,' | grep -o '"[0-9a-f]\{16\}\.[a-z]*"' | tr -d '"' || true)"
newest_include=0
if [[ -d shaders ]]; then
    newest_include="$(find shaders -type f \( -name '*.hlsli' -o -name '*.h' \) -printf '%T@\n' \
        | sort -n | tail -n1 | cut -d. -f1)"
    newest_include="${newest_include:-0}"
fi

stage="$(mktemp -d "${TMPDIR:-/tmp}/rvi-engine.XXXXXX")"
trap 'rm -rf "$stage"' EXIT
mkdir -p "$stage/scripts" "$stage/config" "$stage/licenses" "$stage/shader-replace"

log "Staging $tag ($short)"
install -m 644 "$exe" "$stage/vodka.exe"
count=0
for sub in "" "heap-2097152"; do
    src_dir="$shaders${sub:+/$sub}"
    [[ -d "$src_dir" ]] || continue
    dest_dir="$stage/shader-replace${sub:+/$sub}"
    mkdir -p "$dest_dir"
    while IFS= read -r -d '' f; do
        name="$(basename "$f")"
        [[ "$name" =~ $name_re ]] || continue
        stem="${name%.*}"
        if [[ -n "$retired" ]] && grep -qx -F "$stem" <<<"$retired"; then
            continue
        fi
        if [[ "$name" == *.dxil ]]; then
            [[ "$(stat -c %s "$f")" -ge 32 ]] || die "$f is truncated; rebuild"
            m="$(stat -c %Y "$f")"
            source_file="shaders/replace/$stem.hlsl"
            [[ -f "$source_file" ]] || die "no matching source for $f"
            (( m >= newest_include )) && [[ ! "$source_file" -nt "$f" ]] || die "$f is older than its source or includes; rebuild"
        fi
        install -m 644 "$f" "$dest_dir/$name"
        count=$((count + 1))
    done < <(find "$src_dir" -maxdepth 1 -type f -print0)
done
dxil_count="$(find "$stage/shader-replace" -name '*.dxil' | wc -l)"
(( dxil_count > 0 )) || die "no replacement DXILs were found in $shaders"

for f in scripts/run-linux.sh scripts/auto-bench.py scripts/verify-log.sh; do
    [[ -f "$f" ]] || die "$f is missing"
    install -m 755 "$f" "$stage/$f"
done
[[ -f scripts/get-runtimes-linux.sh ]] && install -m 755 scripts/get-runtimes-linux.sh "$stage/scripts/get-runtimes-linux.sh"
install -m 644 scripts/portwatch_log.py scripts/fsr4-provision.py "$stage/scripts/"
install -d "$stage/scripts/lib"
install -m 644 scripts/lib/hwdetect.sh scripts/lib/fsr4.sh scripts/lib/resolutions.txt "$stage/scripts/lib/"
install -D -m 644 docs/ultrawide-amd.md "$stage/docs/ultrawide-amd.md"
[[ -f docs/ultrawide-rdna2-073.md ]] && install -D -m 644 docs/ultrawide-rdna2-073.md "$stage/docs/ultrawide-rdna2-073.md"
install -m 644 config/mangohud.conf "$stage/config/mangohud.conf"
install -m 644 LICENSE "$stage/LICENSE"
for f in README-LINUX-AMD.md CHANGELOG.md; do
    [[ -f "$f" ]] && install -m 644 "$f" "$stage/$f"
done
for pair in "crates/larp-gpu/d3d12ma/LICENSE.txt:D3D12MA-LICENSE.txt" \
            "crates/larp-gpu/d3d12ma/NOTICES.txt:D3D12MA-NOTICES.txt" \
            "crates/larp-ultrawide/CREDITS.txt:VI-Ultrawide-CREDITS.txt"; do
    src="${pair%%:*}"
    [[ -f "$src" ]] && install -m 644 "$src" "$stage/licenses/${pair##*:}"
done
rmdir "$stage/licenses" 2>/dev/null || true
bash -n "$stage/scripts/run-linux.sh" || die "run-linux.sh has a syntax error"

# Reproducible timestamps: the commit time.
epoch="$(git log -1 --format=%ct)"
built_at="$(date -u -d "@$(stat -c %Y "$exe")" +%Y-%m-%dT%H:%M:%SZ)"

log "Writing ENGINE_MANIFEST.json"
python3 - "$stage" "$tag" "$commit" "$built_at" "$mesa_min" "$vkd3d_min" "$proton_hint" <<'PY'
import hashlib, json, os, sys
stage, tag, commit, built_at, mesa_min, vkd3d_min, proton_hint = sys.argv[1:8]
files = {}
for dirpath, dirnames, filenames in os.walk(stage):
    dirnames.sort()
    for name in sorted(filenames):
        path = os.path.join(dirpath, name)
        rel = os.path.relpath(path, stage).replace(os.sep, "/")
        if rel == "ENGINE_MANIFEST.json":
            continue
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        files[rel] = h.hexdigest()
requires = {k: v for k, v in (("mesa_min", mesa_min), ("vkd3d_min", vkd3d_min), ("proton_hint", proton_hint)) if v}
for k in ("mesa_min", "vkd3d_min"):
    if k not in requires:
        print(f"    note: requires.{k} is not set (pass --{k.replace('_', '-')} to enforce it)")
manifest = {
    "schema": 1,
    "tag": tag,
    "commit": commit,
    "built_at": built_at,
    "requires": requires,
    "layout": "repo-relative; vodka.exe and shader-replace/ at the root",
    "files": dict(sorted(files.items())),
}
with open(os.path.join(stage, "ENGINE_MANIFEST.json"), "w", encoding="utf-8") as fh:
    json.dump(manifest, fh, indent=2)
    fh.write("\n")
print(f"    {len(files)} files")
PY

# ------------------------------------------------------------------ pack
mkdir -p "$out"
base="RadeonVI-engine-linux-x86_64-$tag"
list="$stage.list"
(cd "$stage" && find . -type f -printf '%P\n' | LC_ALL=C sort) > "$list"
trap 'rm -rf "$stage" "$list"' EXIT
tar_args=(--sort=name --owner=0 --group=0 --numeric-owner --mtime="@$epoch"
          --mode='u+rwX,go+rX,go-w' --format=gnu -C "$stage" -T "$list" -cf -)

log "Packing $base.tar.zst"
tar "${tar_args[@]}" | zstd -q -19 -T0 -o "$out/$base.tar.zst" -f
assets=("$base.tar.zst")
if [[ "$want_xz" == 1 ]]; then
    log "Packing $base.tar.xz (fallback for hosts without zstd)"
    tar "${tar_args[@]}" | xz -9 -T0 -c > "$out/$base.tar.xz"
    assets+=("$base.tar.xz")
fi
(cd "$out" && sha256sum "${assets[@]}" > SHA256SUMS)

# ---------------------------------------------------------------- verify
log "Verifying the archive against its manifest"
check="$(mktemp -d "${TMPDIR:-/tmp}/rvi-engine-check.XXXXXX")"
trap 'rm -rf "$stage" "$list" "$check"' EXIT
zstd -q -dc "$out/$base.tar.zst" | tar -C "$check" -xf -
python3 - "$check" <<'PY'
import hashlib, json, os, sys
root = sys.argv[1]
m = json.load(open(os.path.join(root, "ENGINE_MANIFEST.json"), encoding="utf-8"))
bad = []
for rel, want in m["files"].items():
    p = os.path.join(root, *rel.split("/"))
    if not os.path.isfile(p):
        bad.append("missing " + rel)
        continue
    if hashlib.sha256(open(p, "rb").read()).hexdigest() != want:
        bad.append("mismatch " + rel)
extra = []
for dirpath, _, names in os.walk(root):
    for n in names:
        rel = os.path.relpath(os.path.join(dirpath, n), root).replace(os.sep, "/")
        if rel != "ENGINE_MANIFEST.json" and rel not in m["files"]:
            extra.append(rel)
if bad or extra:
    sys.exit("verify failed: " + ", ".join(bad + ["unexpected " + e for e in extra]))
print(f"    ok: {len(m['files'])} files")
PY

xz_arg=""
[[ "$want_xz" == 1 ]] && xz_arg="\"$out/$base.tar.xz\" "
echo
log "Done ($count shader files, $dxil_count DXILs)"
(cd "$out" && ls -l "${assets[@]}" SHA256SUMS && cat SHA256SUMS)
cat <<EOF

To publish (run by hand; this script never uploads):
  gh release create $tag \\
    "$out/$base.tar.zst" ${xz_arg}"$out/SHA256SUMS" \\
    -R $publish_repo --verify-tag --title "RadeonVI $tag"
Never publish to the 'origin' remote if it points at another fork.
EOF
