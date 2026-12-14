# The AMD FidelityFX SDK 2.4.0 DLLs scripts/get-runtimes-linux.sh fetches
# (same commit and SHA-256s), as the fsr/ folder run-linux.sh looks for.
{
  lib,
  stdenvNoCC,
  fetchurl,
}:
let
  base = "https://github.com/GPUOpen-LibrariesAndSDKs/FidelityFX-SDK/raw/7539ae8b6568ad29ed78a753404351daf3b5cca7/Kits/FidelityFX";
  files = {
    "amd_fidelityfx_loader_dx12.dll" = {
      path = "signedbin/amd_fidelityfx_loader_dx12.dll";
      sha256 = "e2191d3c0828be45eb8affd4e3ec0378f2293adc345b772a7170edcf3b021ecb";
    };
    "amd_fidelityfx_upscaler_dx12.dll" = {
      path = "signedbin/amd_fidelityfx_upscaler_dx12.dll";
      sha256 = "aad4fccccb29084a655f9a4f9f613bd22c8c03fb4a0f8840148cc6543b4ccace";
    };
    "amd_fidelityfx_framegeneration_dx12.dll" = {
      path = "signedbin/amd_fidelityfx_framegeneration_dx12.dll";
      sha256 = "e6843252f58b0341a0d80f6a20bc0d840643ee95bc48c22cac08745344577bb6";
    };
    "LICENSE.md" = {
      path = "docs/license.md";
      sha256 = "32357259b965d6a8001e9e508ba60eda6034027c5923a7d226ffbaff813c2bfb";
    };
  };
in
stdenvNoCC.mkDerivation {
  pname = "fidelityfx-sdk-dx12-runtime";
  version = "2.4.0";

  srcs = lib.mapAttrsToList (
    name: f:
    fetchurl {
      inherit name;
      url = "${base}/${f.path}";
      inherit (f) sha256;
    }
  ) files;

  dontUnpack = true;
  dontBuild = true;
  dontFixup = true;

  installPhase = ''
    runHook preInstall
    mkdir -p $out
    for f in $srcs; do
      install -m644 "$f" "$out/''${f#*-}"
    done
    runHook postInstall
  '';

  meta = {
    description = "AMD FidelityFX SDK 2.4.0 DX12 runtime DLLs (FSR upscaling and frame generation)";
    homepage = "https://github.com/GPUOpen-LibrariesAndSDKs/FidelityFX-SDK";
    license = lib.licenses.mit;
    sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
    platforms = lib.platforms.all;
  };
}
