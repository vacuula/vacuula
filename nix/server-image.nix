{
  lib,
  dockerTools,
  bash,
  coreutils,
  openssl,
  callPackage,
}: let
  frontend = callPackage ./frontend.nix {};
  server = callPackage ./server.nix {};

  path = lib.makeBinPath [
    bash
    coreutils
    openssl
    server
  ];
in
  dockerTools.buildLayeredImage {
    name = "vacuula";
    tag = "latest";

    # Dockerfile-compatible /server layout: the server resolves alembic.ini,
    # migrations, ssl and web relative to its working directory.
    extraCommands = ''
      mkdir -p server/ssl server/data server/web
      cp ${server}/share/vacuula/alembic.ini server/alembic.ini
      cp -r ${server}/share/vacuula/migrations server/migrations
      cp ${server}/share/vacuula/ssl/vacuula.cnf server/ssl/vacuula.cnf
      cp -r ${frontend}/dist/. server/web/
      chmod -R u+w server
    '';

    contents = [
      bash
      coreutils
      openssl
      server
    ];

    config = {
      WorkingDir = "/server";
      Env = [
        "PATH=${path}"
        "PYTHONUNBUFFERED=1"
        "GEN3_PORT=335"
        "GEN4_PORT=3443"
        "VACUULA_PORT=8050"
        "GEN3_ENABLED=true"
        "GEN4_ENABLED=true"
        "MDNS_ENABLED=true"
        "LOG_LEVEL=info"
      ];
      ExposedPorts = {
        "335/tcp" = {};
        "3443/tcp" = {};
        "8050/tcp" = {};
      };
      Volumes = {"/server/data" = {};};
      Cmd = [
        "${bash}/bin/bash"
        "-c"
        "alembic upgrade head && exec vacuula-server"
      ];
    };
  }
