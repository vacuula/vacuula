{
  lib,
  stdenv,
  fetchPnpmDeps,
  nodejs,
  pnpm_11,
  pnpmConfigHook,
}: let
  version = (builtins.fromTOML (builtins.readFile ../server/pyproject.toml)).project.version;
in
  stdenv.mkDerivation (finalAttrs: {
    pname = "vacuula-frontend";
    inherit version;

    src = lib.fileset.toSource {
      root = ../app;
      fileset = ../app;
    };

    pnpmDeps = fetchPnpmDeps {
      inherit (finalAttrs) pname version src;
      pnpm = pnpm_11;
      fetcherVersion = 5;
      hash = "sha256-rgtkwMw7LpIskt397UNNmXPSw7aYHMuK4utX2aCVCkw=";
    };

    nativeBuildInputs = [
      nodejs
      pnpm_11
      pnpmConfigHook
    ];

    # Upstream's Docker build runs Vite directly without the TypeScript check.
    buildPhase = ''
      runHook preBuild
      pnpm vite build
      runHook postBuild
    '';

    installPhase = ''
      runHook preInstall

      mkdir -p "$out"
      cp -r dist "$out/dist"

      runHook postInstall
    '';

    meta = {
      description = "Vacuula web interface";
      homepage = "https://github.com/vacuula/vacuula";
      license = lib.licenses.agpl3Only;
      platforms = lib.platforms.linux;
    };
  })
