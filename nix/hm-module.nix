# programs.radeonvi for Home Manager: the package, and optionally the user's
# linux.env (~/.config/vodka-linux-amd/linux.env), which scripts/run-linux.sh
# and the launcher read.
self:
{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.programs.radeonvi;
  toValue = v: if lib.isBool v then (if v then "1" else "0") else toString v;
  envFile = lib.concatStrings (
    lib.mapAttrsToList (k: v: "${k}=${lib.escapeShellArg (toValue v)}\n") cfg.settings
  );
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

    finalPackage = lib.mkOption {
      type = lib.types.package;
      readOnly = true;
      description = "The package with the runtime choices above applied.";
    };

    settings = lib.mkOption {
      type =
        with lib.types;
        attrsOf (oneOf [
          str
          int
          bool
          path
        ]);
      default = { };
      example = lib.literalExpression ''
        {
          GAME_DIR = "/games/title";
          PROTON_DIR = "/home/me/.local/share/Steam/compatibilitytools.d/GE-Proton11-18";
          LARP_RESOLUTION = "3440x1440";
          LARP_HDR = true;
          LARP_ANISO_MIN = 8;
        }
      '';
      description = ''
        Variables for linux.env (see linux.env.example). Booleans become 1 or
        0. When set, the file is managed by Home Manager and read-only, so the
        launcher's "Save Paths" cannot change it; leave this empty to keep
        editing paths in the launcher.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    programs.radeonvi.finalPackage = cfg.package.override {
      withD3DCompiler = cfg.d3dcompiler.enable;
      withFidelityFX = cfg.fidelityfx.enable;
    };
    home.packages = [ cfg.finalPackage ];
    xdg.configFile."vodka-linux-amd/linux.env" = lib.mkIf (cfg.settings != { }) {
      text = "# Managed by Home Manager (programs.radeonvi.settings).\n" + envFile;
    };
  };
}
