{
  description = "RadeonVI: VODKA for Linux + AMD Radeon (Mesa RADV, GE-Proton, Wayland HDR10)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";
    rust-overlay = {
      url = "github:oxalica/rust-overlay";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      rust-overlay,
    }:
    let
      inherit (nixpkgs) lib;
      system = "x86_64-linux";

      # vodka.exe links against the MSVC CRT and Windows SDK (nixpkgs'
      # windows.sdk). The maintainer has accepted Microsoft's license terms
      # for it (https://visualstudio.microsoft.com/license-terms/mt644918/),
      # the same terms cargo-xwin accepts in linux/build.sh.
      nixpkgsConfig = {
        microsoftVisualStudioLicenseAccepted = true;
        allowUnfreePredicate =
          pkg:
          builtins.elem (lib.getName pkg) [
            "win-sdk"
            "xwin-fetch-msvc"
          ];
      };

      version =
        let
          base = "0.7.5";
        in
        if self ? shortRev then "${base}-${self.shortRev}" else "${base}-dirty";
      buildId = "${self.shortRev or self.dirtyShortRev or "nix"}-rdna2-nix";

      overlay = final: prev: {
        radeonvi-engine =
          let
            rustToolchain =
              (rust-overlay.lib.mkRustBin { } final).fromRustupToolchainFile
                ./rust-toolchain.toml;
          in
          final.callPackage ./nix/engine.nix {
            inherit rustToolchain version buildId;
            rustPlatform = final.makeRustPlatform {
              cargo = rustToolchain;
              rustc = rustToolchain;
            };
          };
        radeonvi = final.callPackage ./nix/package.nix {
          inherit version;
          engine = final.radeonvi-engine;
        };
      };

      pkgs = import nixpkgs {
        inherit system;
        config = nixpkgsConfig;
        overlays = [ overlay ];
      };
    in
    {
      overlays.default = overlay;

      nixosModules.default = import ./nix/nixos-module.nix self;
      homeManagerModules.default = import ./nix/hm-module.nix self;

      packages.${system} = {
        default = pkgs.radeonvi;
        inherit (pkgs) radeonvi radeonvi-engine;
      };

      apps.${system} = {
        default = {
          type = "app";
          program = lib.getExe' pkgs.radeonvi "radeonvi-launcher";
        };
        run = {
          type = "app";
          program = lib.getExe pkgs.radeonvi;
        };
      };

      # The Rust toolchain, LLVM (clang-cl, lld-link, llvm-lib) and dxc of
      # the engine build, plus shellcheck for the Linux scripts.
      devShells.${system}.default = pkgs.mkShell {
        inputsFrom = [ pkgs.radeonvi-engine ];
        packages = [ pkgs.shellcheck ];
      };

      formatter.${system} = pkgs.nixfmt;
    };
}
