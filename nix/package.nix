# RadeonVI for Linux + AMD: the engine with the release bundle's layout
# (what scripts/package-engine.sh packs), the GTK4 launcher and commands for
# the Linux scripts.
#
# The launch scripts run Proton's own Wine directly, as they do on any
# distribution. On NixOS that needs programs.nix-ld (or steam-run) for
# Proton's binaries, as Proton outside Steam always does there. GameMode,
# MangoHud and pkexec come from the system PATH when installed.
{
  lib,
  stdenvNoCC,
  callPackage,
  makeShellWrapper,
  wrapGAppsHook4,
  gobject-introspection,
  copyDesktopItems,
  makeDesktopItem,
  icoutils,
  python3,
  gtk4,
  libadwaita,
  bash,
  coreutils,
  diffutils,
  findutils,
  gawk,
  gnugrep,
  gnused,
  util-linux,
  procps,
  pciutils,
  vulkan-tools,
  xrandr,
  curl,
  xz,
  zstd,
  git,
  mangohud,
  engine,
  version,
  d3dcompiler_47,
  fidelityfx,
  # Microsoft's d3dcompiler_47.dll (unfree, Windows SDK license): without it
  # Wine's builtin compiler is used and host ray tracing turns off.
  withD3DCompiler ? true,
  # AMD FidelityFX SDK 2.4.0 DLLs (MIT) as fsr/: FSR upscaling and frame
  # generation without running radeonvi-get-runtimes.
  withFidelityFX ? true,
  # MangoHud for --hud and the per-frame logs behind PortWatch Lab frame-time
  # logs (auto-bench --frames / --portwatch-evidence), its Vulkan layer found
  # through XDG_DATA_DIRS.
  withMangoHud ? true,
  # Defaults for the launch environment, baked into the wrappers (the
  # environment and linux.env still win), e.g. { LARP_HDR = "0"; }.
  extraEnv ? { },
}:
let
  fs = lib.fileset;
  python = python3.withPackages (ps: [ ps.pygobject3 ]);
  runtimePath =
    lib.makeBinPath [
      bash
      coreutils
      diffutils
      findutils
      gawk
      gnugrep
      gnused
      util-linux
      procps
      pciutils
      vulkan-tools
      xrandr
      curl
      xz
      zstd
      git
      python
    ]
    + lib.optionalString withMangoHud ":${lib.getBin mangohud}/bin";
  # Runtimes the user adds (fsr/, xess/, SDL3.dll, d3dcompiler_47.dll) go in a
  # folder of theirs; run-linux.sh falls back to the packaged ones beside
  # vodka.exe.
  runtimeDir = ''export VODKA_RUNTIME_DIR="''${VODKA_RUNTIME_DIR:-''${XDG_DATA_HOME:-$HOME/.local/share}/vodka-linux-amd/runtime}"'';
in
stdenvNoCC.mkDerivation (finalAttrs: {
  pname = "radeonvi";
  inherit version;

  src = fs.toSource {
    root = ../.;
    fileset = fs.unions [
      ../scripts/run-linux.sh
      ../scripts/get-runtimes-linux.sh
      ../scripts/auto-bench.py
      ../scripts/ab-bench.py
      ../scripts/verify-log.sh
      ../scripts/portwatch_log.py
      ../scripts/present_stats.py
      ../scripts/fsr4-provision.py
      ../scripts/lib
      ../config
      ../launcher/vodka_launcher.py
      ../launcher/src-tauri/icons/icon.ico
      ../docs/ultrawide-amd.md
      ../linux.env.example
      ../LICENSE
      ../README-LINUX-AMD.md
      ../CHANGELOG.md
      ../crates/larp-gpu/d3d12ma/LICENSE.txt
      ../crates/larp-gpu/d3d12ma/NOTICES.txt
      ../crates/larp-ultrawide/CREDITS.txt
    ];
  };

  strictDeps = true;
  nativeBuildInputs = [
    makeShellWrapper
    wrapGAppsHook4
    gobject-introspection
    copyDesktopItems
    icoutils
  ];
  buildInputs = [
    gtk4
    libadwaita
    python # patchShebangs picks the Python with PyGObject
    bash
  ];

  dontBuild = true;
  dontWrapGApps = true;

  installPhase = ''
    runHook preInstall

    share=$out/share/radeonvi
    mkdir -p "$share" $out/bin
    ln -s ${engine}/vodka.exe "$share/vodka.exe"
    ln -s ${engine}/shader-replace "$share/shader-replace"
    ${lib.optionalString withD3DCompiler ''ln -s ${d3dcompiler_47}/d3dcompiler_47.dll "$share/d3dcompiler_47.dll"''}
    ${lib.optionalString withFidelityFX ''ln -s ${fidelityfx} "$share/fsr"''}

    cp -r scripts config docs "$share/"
    install -Dm755 launcher/vodka_launcher.py "$share/launcher/vodka_launcher.py"
    install -m644 LICENSE README-LINUX-AMD.md CHANGELOG.md linux.env.example "$share/"
    install -Dm644 crates/larp-gpu/d3d12ma/LICENSE.txt "$share/licenses/D3D12MA-LICENSE.txt"
    install -m644 crates/larp-gpu/d3d12ma/NOTICES.txt "$share/licenses/D3D12MA-NOTICES.txt"
    install -m644 crates/larp-ultrawide/CREDITS.txt "$share/licenses/VI-Ultrawide-CREDITS.txt"
    chmod +x "$share"/scripts/*.sh "$share"/scripts/*.py

    icotool -x -o . launcher/src-tauri/icons/icon.ico
    for png in icon_*.png; do
      size=$(sed -E 's/^icon_[0-9]+_([0-9]+)x[0-9]+x[0-9]+\.png$/\1/' <<<"$png")
      install -Dm644 "$png" "$out/share/icons/hicolor/''${size}x''${size}/apps/radeonvi.png"
    done

    runHook postInstall
  '';

  # Shebangs are patched in fixupPhase, before this hook: wrap afterwards so
  # the wrappers point at the patched scripts.
  postFixup = ''
    share=$out/share/radeonvi
    common=(--prefix PATH : ${runtimePath} --run ${lib.escapeShellArg runtimeDir} \
      --set-default RADEONVI_VERSION ${lib.escapeShellArg version} \
      --set-default LARP_PORTWATCH_CMD radeonvi-portwatch ${lib.optionalString withMangoHud "--prefix XDG_DATA_DIRS : ${mangohud}/share"} ${
        lib.escapeShellArgs (
          lib.concatLists (
            lib.mapAttrsToList (k: v: [
              "--set-default"
              k
              (toString v)
            ]) extraEnv
          )
        )
      })
    makeShellWrapper "$share/scripts/run-linux.sh" $out/bin/radeonvi "''${common[@]}"
    makeShellWrapper "$share/scripts/get-runtimes-linux.sh" $out/bin/radeonvi-get-runtimes "''${common[@]}"
    makeShellWrapper "$share/scripts/auto-bench.py" $out/bin/radeonvi-bench "''${common[@]}"
    makeShellWrapper "$share/scripts/verify-log.sh" $out/bin/radeonvi-verify-log "''${common[@]}"
    makeShellWrapper "$share/scripts/portwatch_log.py" $out/bin/radeonvi-portwatch "''${common[@]}"
    makeShellWrapper "$share/launcher/vodka_launcher.py" $out/bin/radeonvi-launcher \
      "''${common[@]}" "''${gappsWrapperArgs[@]}"
  '';

  desktopItems = [
    (makeDesktopItem {
      name = "radeonvi";
      desktopName = "RadeonVI";
      comment = "Configure and launch RadeonVI on Linux with AMD Radeon graphics";
      exec = "radeonvi-launcher";
      icon = "radeonvi";
      categories = [ "Game" ];
    })
  ];

  passthru = { inherit engine d3dcompiler_47 fidelityfx; };

  meta = {
    description = "Linux + AMD Radeon fork of VODKA: engine, shader packs, launcher and scripts";
    homepage = "https://github.com/Andbal23/RadeonVI";
    license = lib.licenses.gpl3Plus;
    mainProgram = "radeonvi";
    platforms = [ "x86_64-linux" ];
  };
})
