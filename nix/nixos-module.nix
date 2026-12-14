# programs.radeonvi: the package, plus the system pieces the launch scripts
# use: nix-ld for Proton's own Wine (run outside Steam), GameMode, and
# optionally user access to /dev/ntsync.
self:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.programs.radeonvi;
in
{
  options.programs.radeonvi = {
    enable = lib.mkEnableOption "RadeonVI, VODKA for Linux + AMD Radeon";

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.radeonvi;
      defaultText = lib.literalExpression "radeonvi.packages.\${system}.radeonvi";
      description = "The RadeonVI package.";
    };

    d3dcompiler.enable = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Ship Microsoft's d3dcompiler_47.dll (Windows SDK license terms) for
        the launch to copy into the Wine prefix. Without it Wine's builtin
        compiler is used and host ray tracing turns off.
      '';
    };

    fidelityfx.enable = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Ship the AMD FidelityFX SDK 2.4.0 DLLs (MIT) as the fsr/ runtime, for
        FSR upscaling and frame generation. An fsr/ folder in
        VODKA_RUNTIME_DIR still takes precedence.
      '';
    };

    environment = lib.mkOption {
      type =
        with lib.types;
        attrsOf (oneOf [
          str
          int
        ]);
      default = { };
      example = {
        LARP_HDR = "0";
        LARP_ANISO_MIN = 8;
      };
      description = ''
        Defaults for the launch environment (see linux.env.example), baked
        into the package's commands. The environment and linux.env still
        take precedence.
      '';
    };

    wineWrapper = lib.mkOption {
      type = with lib.types; nullOr str;
      default = lib.getExe pkgs.steam-run;
      defaultText = lib.literalExpression "lib.getExe pkgs.steam-run";
      description = ''
        The command Wine runs inside (LARP_WINE_WRAPPER). Proton's Wine starts
        32-bit helpers on every launch, which need /lib/ld-linux.so.2 and
        32-bit libraries that NixOS does not provide outside an FHS runtime;
        nix-ld only covers 64-bit programs. steam-run is unfree, like Steam.
        Null runs Wine directly.
      '';
    };

    proton.package = lib.mkOption {
      type = with lib.types; nullOr package;
      default = null;
      example = lib.literalExpression "pkgs.proton-ge-bin";
      description = ''
        A Proton to launch with (its steamcompattool output when it has one),
        set as PROTON_DIR for the package's commands. Null finds one in the
        Steam folders and STEAM_EXTRA_COMPAT_TOOLS_PATHS. RadeonVI is tested
        with GE-Proton 11-16 and later.
      '';
    };

    gpuPerf = {
      enable = lib.mkEnableOption ''
        write access to amdgpu's power_dpm_force_performance_level for a
        group, so the launch can hold the card at its top power state for the
        run without GameMode's helper or pkexec'';
      group = lib.mkOption {
        type = lib.types.str;
        default = "video";
        description = "The group that may set the AMD card's performance level.";
      };
    };

    finalPackage = lib.mkOption {
      type = lib.types.package;
      readOnly = true;
      description = "The package with the runtime choices above applied.";
    };

    nix-ld.enable = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Enable programs.nix-ld. The launch runs GE-Proton's Wine directly,
        outside Steam and its runtime, which on NixOS needs nix-ld.
      '';
    };

    gamemode.enable = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Enable GameMode, which the launch uses through gamemoderun when it is
        on PATH. Add your user to the "gamemode" group for its CPU governor
        and GPU changes.
      '';
    };

    ntsync.enable = lib.mkEnableOption ''
      the ntsync kernel module and read/write access to /dev/ntsync for the
      logged-in user, so Wine can use ntsync (WINENTSYNC=1) instead of
      fsync'';
  };

  config = lib.mkIf cfg.enable (
    lib.mkMerge [
      {
        environment.systemPackages = [ cfg.finalPackage ];
        programs.radeonvi.finalPackage = cfg.package.override {
          withD3DCompiler = cfg.d3dcompiler.enable;
          withFidelityFX = cfg.fidelityfx.enable;
          extraEnv =
            lib.optionalAttrs (cfg.wineWrapper != null) { LARP_WINE_WRAPPER = cfg.wineWrapper; }
            // lib.optionalAttrs (cfg.proton.package != null) {
              PROTON_DIR = "${cfg.proton.package.steamcompattool or cfg.proton.package}";
            }
            // cfg.environment;
        };
      }
      (lib.mkIf cfg.nix-ld.enable { programs.nix-ld.enable = lib.mkDefault true; })
      (lib.mkIf cfg.gamemode.enable { programs.gamemode.enable = lib.mkDefault true; })
      (lib.mkIf cfg.gpuPerf.enable {
        # the file appears once amdgpu has bound the card, with its drm node
        services.udev.extraRules = ''
          ACTION=="add|change", SUBSYSTEM=="drm", KERNEL=="card[0-9]*", DRIVERS=="amdgpu", RUN+="${pkgs.coreutils}/bin/chgrp ${cfg.gpuPerf.group} /sys%p/device/power_dpm_force_performance_level", RUN+="${pkgs.coreutils}/bin/chmod g+w /sys%p/device/power_dpm_force_performance_level"
        '';
      })
      (lib.mkIf cfg.ntsync.enable {
        boot.kernelModules = [ "ntsync" ];
        # uaccess is applied in 73-seat-late.rules: a rule in extraRules (99-local.rules) comes too late
        services.udev.packages = [
          (pkgs.writeTextDir "lib/udev/rules.d/70-radeonvi-ntsync.rules" ''
            KERNEL=="ntsync", MODE="0660", TAG+="uaccess"
          '')
        ];
      })
    ]
  );
}
