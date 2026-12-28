{
  config,
  lib,
  ...
}: let
  cfg = config.services.vacuula;
in {
  options.services.vacuula = {
    enable = lib.mkEnableOption "Vacuula robot vacuum server";

    image = lib.mkOption {
      type = lib.types.str;
      default = "ghcr.io/vacuula/vacuula:latest";
      description = "Docker image used to run the Vacuula server.";
    };

    backend = lib.mkOption {
      type = lib.types.enum ["docker" "podman"];
      default = "docker";
      description = "OCI container backend used for the Vacuula container.";
    };

    dataDir = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/vacuula";
      description = "Host directory mounted at /server/data inside the container.";
    };

    hostIp = lib.mkOption {
      type = lib.types.str;
      default = "0.0.0.0";
      description = "IP address the server binds to (HOST_IP).";
    };

    timezone = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = config.time.timeZone;
      defaultText = lib.literalExpression "config.time.timeZone";
      description = "IANA timezone used for robot schedules (VACUULA_TZ).";
    };

    gen3Port = lib.mkOption {
      type = lib.types.port;
      default = 335;
      description = "Port Gen3 robots connect to.";
    };

    gen4Port = lib.mkOption {
      type = lib.types.port;
      default = 3443;
      description = "Port Gen4 robots connect to.";
    };

    vacuulaPort = lib.mkOption {
      type = lib.types.port;
      default = 8050;
      description = "HTTP port for the web UI, API and installer.";
    };

    gen3Enabled = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Enable the Gen3 robot listener.";
    };

    gen4Enabled = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Enable the Gen4 robot listener.";
    };

    mdnsEnabled = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Advertise the server via mDNS.";
    };

    logLevel = lib.mkOption {
      type = lib.types.enum ["debug" "info" "warning" "error"];
      default = "info";
      description = "Server log level.";
    };

    openFirewall = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Open the Vacuula server ports in the NixOS firewall.";
    };

    extraEnvironment = lib.mkOption {
      type = lib.types.attrsOf lib.types.str;
      default = {};
      description = "Additional environment variables passed to the container.";
    };
  };

  config = lib.mkIf cfg.enable (lib.mkMerge [
    (lib.mkIf (cfg.backend == "docker") {
      virtualisation.docker.enable = lib.mkDefault true;
    })

    (lib.mkIf (cfg.backend == "podman") {
      virtualisation.podman.enable = lib.mkDefault true;
    })

    {
      assertions = [
        {
          assertion =
            cfg.gen3Port
            != cfg.gen4Port
            && cfg.gen3Port != cfg.vacuulaPort
            && cfg.gen4Port != cfg.vacuulaPort;
          message = "services.vacuula: gen3Port, gen4Port and vacuulaPort must be unique.";
        }
        {
          assertion = cfg.gen3Enabled -> (cfg.gen3Port >= 100 && cfg.gen3Port <= 999);
          message = "services.vacuula: gen3Port must be in the range 100-999.";
        }
      ];

      virtualisation.oci-containers.backend = lib.mkDefault cfg.backend;

      virtualisation.oci-containers.containers.vacuula = {
        image = cfg.image;
        autoStart = true;
        extraOptions = ["--network=host"];
        volumes = ["${cfg.dataDir}:/server/data"];
        environment =
          {
            GEN3_PORT = toString cfg.gen3Port;
            GEN4_PORT = toString cfg.gen4Port;
            VACUULA_PORT = toString cfg.vacuulaPort;
            GEN3_ENABLED = lib.boolToString cfg.gen3Enabled;
            GEN4_ENABLED = lib.boolToString cfg.gen4Enabled;
            MDNS_ENABLED = lib.boolToString cfg.mdnsEnabled;
            LOG_LEVEL = cfg.logLevel;
            HOST_IP = cfg.hostIp;
          }
          // lib.optionalAttrs (cfg.timezone != null) {
            VACUULA_TZ = cfg.timezone;
          }
          // cfg.extraEnvironment;
      };

      systemd.tmpfiles.rules = [
        "d ${cfg.dataDir} 0750 root root -"
      ];

      networking.firewall = lib.mkIf cfg.openFirewall {
        allowedTCPPorts =
          lib.optionals cfg.gen3Enabled [cfg.gen3Port]
          ++ lib.optionals cfg.gen4Enabled [cfg.gen4Port]
          ++ [cfg.vacuulaPort];
        allowedUDPPorts = lib.optionals cfg.mdnsEnabled [5353];
      };
    }
  ]);
}
