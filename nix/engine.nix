# vodka.exe and its replacement shader packs, cross-compiled for
# x86_64-pc-windows-msvc the way scripts/build-linux.sh does it: clang-cl,
# llvm-lib and lld-link against the MSVC CRT and Windows SDK from nixpkgs'
# windows.sdk, and the native Linux dxc for the 1M and 2M DXIL packs.
{
  lib,
  stdenv,
  rustPlatform,
  rustToolchain,
  llvmPackages,
  directx-shader-compiler,
  windows,
  version,
  # Embedded as BUILD_ID. Default: the hash of the engine's sources.
  buildId ? null,
}:
let
  target = "x86_64-pc-windows-msvc";
  targetEnv = lib.toUpper (builtins.replaceStrings [ "-" ] [ "_" ] target);
  sdk = windows.sdk;
  fs = lib.fileset;
in
stdenv.mkDerivation (finalAttrs: {
  pname = "radeonvi-engine";
  inherit version;

  src = fs.toSource {
    root = ../.;
    fileset = fs.unions [
      ../Cargo.toml
      ../Cargo.lock
      ../rust-toolchain.toml
      ../.cargo
      ../apps
      ../crates
      ../shaders
      ../third-party
    ];
  };

  cargoDeps = rustPlatform.importCargoLock { lockFile = ../Cargo.lock; };

  strictDeps = true;
  nativeBuildInputs = [
    rustPlatform.cargoSetupHook
    rustToolchain
    llvmPackages.clang-unwrapped # clang-cl
    llvmPackages.lld # lld-link
    llvmPackages.llvm # llvm-lib
    directx-shader-compiler
  ];

  env = {
    VODKA_BUILD_ID =
      if buildId != null then
        buildId
      else
        "src-${builtins.substring 0 12 (builtins.baseNameOf finalAttrs.src)}-rdna2-nix";
    DXC = lib.getExe' directx-shader-compiler "dxc";
    # rust-toolchain.toml pins a channel; the toolchain from the flake is
    # already that channel, so keep rustup shims (if any) out of the way.
    RUSTUP_TOOLCHAIN = "";
    "CARGO_TARGET_${targetEnv}_LINKER" = "lld-link";
    "CARGO_TARGET_${targetEnv}_RUSTFLAGS" = lib.concatStringsSep " " [
      "-C target-cpu=x86-64-v3"
      "-L native=${sdk}/crt/lib/x64"
      "-L native=${sdk}/sdk/lib/um/x64"
      "-L native=${sdk}/sdk/lib/ucrt/x64"
    ];
    "CC_x86_64_pc_windows_msvc" = "clang-cl";
    "CXX_x86_64_pc_windows_msvc" = "clang-cl";
    "AR_x86_64_pc_windows_msvc" = "llvm-lib";
  };

  # The SDK's headers include <Intsafe.h>, which the splat only has as
  # intsafe.h; a compat folder supplies the other spelling (as
  # build-linux.sh does).
  preBuild = ''
    compat_inc=$NIX_BUILD_TOP/msvc-compat-inc
    mkdir -p "$compat_inc"
    ln -s ${sdk}/sdk/include/shared/intsafe.h "$compat_inc/Intsafe.h"

    flags="--target=${target} -march=x86-64-v3 -Wno-unused-command-line-argument"
    for dir in "$compat_inc" ${sdk}/crt/include ${sdk}/sdk/include/ucrt \
               ${sdk}/sdk/include/um ${sdk}/sdk/include/shared ${sdk}/sdk/include/winrt; do
      flags+=" -imsvc $dir"
    done
    export CFLAGS_x86_64_pc_windows_msvc="$flags"
    export CXXFLAGS_x86_64_pc_windows_msvc="$flags"
  '';

  buildPhase = ''
    runHook preBuild
    cargo build --offline --locked --release --target ${target} -p larp -j "$NIX_BUILD_CORES"
    runHook postBuild
  '';

  # The same files scripts/package-engine.sh ships: vodka.exe beside
  # shader-replace/, the strict file-name pattern, minus RETIRED_ALL.
  installPhase = ''
    runHook preInstall

    install -Dm644 target/${target}/release/vodka.exe "$out/vodka.exe"

    name_re='^[0-9a-f]{16}\.(compute|pixel|vertex|mesh)\.(dxil|views|interface)$'
    retired="$(sed -n '/^const RETIRED_ALL: &\[&str\] = &\[/,/^\];/p' crates/larp-gpu/src/shader_replace.rs \
        | sed 's,//.*$,,' | grep -o '"[0-9a-f]\{16\}\.[a-z]*"' | tr -d '"' || true)"
    for sub in "" heap-2097152; do
      src_dir=target/shader-replace''${sub:+/$sub}
      [[ -d $src_dir ]] || continue
      dest_dir=$out/shader-replace''${sub:+/$sub}
      mkdir -p "$dest_dir"
      for f in "$src_dir"/*; do
        name=''${f##*/}
        [[ -f $f && $name =~ $name_re ]] || continue
        if [[ -n $retired ]] && grep -qxF "''${name%.*}" <<<"$retired"; then continue; fi
        install -m644 "$f" "$dest_dir/$name"
      done
    done
    dxils=$(find "$out/shader-replace" -name '*.dxil' | wc -l)
    (( dxils > 0 )) || { echo "no replacement DXILs were built" >&2; exit 1; }
    echo "installed $dxils DXILs"

    runHook postInstall
  '';

  # A Windows executable and DXIL blobs: nothing for patchelf or strip.
  dontFixup = true;

  meta = {
    description = "RadeonVI engine (vodka.exe) and AMD replacement shader packs";
    homepage = "https://github.com/Andbal23/RadeonVI";
    license = lib.licenses.gpl3Plus;
    platforms = [ "x86_64-linux" ];
  };
})
