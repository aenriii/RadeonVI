# Microsoft's x64 d3dcompiler_47.dll from the Windows SDK installer media,
# pinned as in linux/setup.sh --install-compiler: the cabinet and the DLL
# are both checked by SHA-256. The launch copies it into the Wine prefix so
# the engine's run-time compute passes (host ray tracing) compile.
{
  lib,
  stdenvNoCC,
  fetchurl,
  cabextract,
}:
stdenvNoCC.mkDerivation {
  pname = "d3dcompiler_47";
  version = "10.0.26100";

  src = fetchurl {
    name = "windows-sdk-d3dcompiler.cab";
    url = "https://download.microsoft.com/download/38ab8f6d-3676-4860-ae84-3361308b9d7f/KIT_BUNDLE_WINDOWSSDK_MEDIACREATION/Installers/61d57a7a82309cd161a854a6f4619e52.cab";
    sha256 = "d951f1eefc051643ed28a0ba8bee804097bb9d6e7ee309d5c1be04f8272c0486";
  };

  nativeBuildInputs = [ cabextract ];

  dontUnpack = true;
  dontBuild = true;
  dontFixup = true;

  installPhase = ''
    runHook preInstall
    member=fil3585cb2ea5db13cc0838f8d06b5c9679
    cabextract -q -L -F "$member" "$src"
    echo "3e56c1a0867aa04cbca948b3664fcac5d51275865cd044a45a3fd6ce636ee914  $member" | sha256sum -c -
    install -Dm644 "$member" "$out/d3dcompiler_47.dll"
    runHook postInstall
  '';

  meta = {
    description = "Microsoft D3DCompiler 47 (x64), for the engine's run-time compute passes under Wine";
    homepage = "https://developer.microsoft.com/en-us/windows/downloads/windows-sdk/";
    license = lib.licenses.unfree; # Microsoft Windows SDK license terms
    sourceProvenance = [ lib.sourceTypes.binaryNativeCode ];
    platforms = lib.platforms.all;
  };
}
