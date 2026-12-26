{
  lib,
  python3Packages,
}: let
  version = (builtins.fromTOML (builtins.readFile ../server/pyproject.toml)).project.version;
in
  python3Packages.buildPythonApplication (finalAttrs: {
    pname = "vacuula-server";
    inherit version;

    # The upstream pyproject requires uv_build <0.13, which is older than the
    # uv-build packaged in nixpkgs. Install the pure-Python package directly.
    format = "other";

    src = lib.fileset.toSource {
      root = ../server;
      fileset = ../server;
    };

    dependencies = with python3Packages; [
      alembic
      greenlet
      ifaddr
      mako
      markupsafe
      numpy
      pillow
      sqlalchemy
      typing-extensions
      tzdata
      tzlocal
      zeroconf
    ];

    dontConfigure = true;
    dontBuild = true;

    installPhase = ''
      runHook preInstall

      sitePackages="$out/${python3Packages.python.sitePackages}"
      mkdir -p "$sitePackages"
      cp -r src/vacuula_server "$sitePackages/vacuula_server"
      cat > "$sitePackages/vacuula_server/_build_version.py" <<EOF
      APP_VERSION = "${finalAttrs.version}"
      EOF

      mkdir -p "$out/share/vacuula/ssl" "$out/bin"
      cp alembic.ini "$out/share/vacuula/alembic.ini"
      cp -r migrations "$out/share/vacuula/migrations"
      cp ssl/vacuula.cnf "$out/share/vacuula/ssl/vacuula.cnf"

      cat > "$out/bin/vacuula-server" <<'EOF'
      #!/usr/bin/env python3
      import sys

      from vacuula_server import main

      sys.exit(main())
      EOF
      chmod +x "$out/bin/vacuula-server"

      cat > "$out/bin/alembic" <<'EOF'
      #!/usr/bin/env python3
      import sys

      from alembic.config import main

      sys.exit(main())
      EOF
      chmod +x "$out/bin/alembic"

      runHook postInstall
    '';

    doCheck = false;
    dontCheckPythonMetadata = true;

    meta = {
      description = "Vacuula server for Neato robot vacuums";
      homepage = "https://github.com/vacuula/vacuula";
      license = lib.licenses.agpl3Only;
      mainProgram = "vacuula-server";
      platforms = lib.platforms.linux;
    };
  })
