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
      # the same terms cargo-xwin accepts in linux/build.sh, and the Windows
      # SDK license terms for d3dcompiler_47.dll.
      nixpkgsConfig = {
        microsoftVisualStudioLicenseAccepted = true;
        allowUnfreePredicate =
          pkg:
          builtins.elem (lib.getName pkg) [
            "win-sdk"
            "xwin-fetch-msvc"
            "d3dcompiler_47"
          ];
      };

      # The newest "## RadeonVI X.Y.Z" heading of CHANGELOG.md; the package
      # adds the commit. The engine keeps the bare version and takes its build
      # id from its own sources, so a commit that leaves them alone reuses it.
      baseVersion =
        let
          heading = lib.findFirst (lib.hasPrefix "## RadeonVI ") null (
            lib.splitString "\n" (builtins.readFile ./CHANGELOG.md)
          );
          base =
            if heading == null then
              "0"
            else
              builtins.head (builtins.match "## RadeonVI ([0-9][0-9.]*).*" heading);
        in
        base;
      version = "${baseVersion}-${self.shortRev or "dirty"}";

      overlay = final: prev: {
        radeonvi-engine =
          let
            rustToolchain =
              (rust-overlay.lib.mkRustBin { } final).fromRustupToolchainFile
                ./rust-toolchain.toml;
          in
          final.callPackage ./nix/engine.nix {
            inherit rustToolchain;
            version = baseVersion;
            rustPlatform = final.makeRustPlatform {
              cargo = rustToolchain;
              rustc = rustToolchain;
            };
          };
        radeonvi-d3dcompiler = final.callPackage ./nix/d3dcompiler.nix { };
        radeonvi-fidelityfx = final.callPackage ./nix/fidelityfx.nix { };
        radeonvi = final.callPackage ./nix/package.nix {
          inherit version;
          engine = final.radeonvi-engine;
          d3dcompiler_47 = final.radeonvi-d3dcompiler;
          fidelityfx = final.radeonvi-fidelityfx;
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
        inherit (pkgs)
          radeonvi
          radeonvi-engine
          radeonvi-d3dcompiler
          radeonvi-fidelityfx
          ;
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
