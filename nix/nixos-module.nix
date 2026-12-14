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
      { environment.systemPackages = [ cfg.package ]; }
      (lib.mkIf cfg.nix-ld.enable { programs.nix-ld.enable = lib.mkDefault true; })
      (lib.mkIf cfg.gamemode.enable { programs.gamemode.enable = lib.mkDefault true; })
      (lib.mkIf cfg.ntsync.enable {
        boot.kernelModules = [ "ntsync" ];
        services.udev.extraRules = ''
          KERNEL=="ntsync", MODE="0660", TAG+="uaccess"
        '';
      })
    ]
  );
}
