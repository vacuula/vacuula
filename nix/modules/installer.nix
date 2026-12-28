{self}: {
  config,
  lib,
  pkgs,
  ...
}: let
  cfg = config.programs.vacuula-installer;
in {
  options.programs.vacuula-installer = {
    enable = lib.mkEnableOption "the Vacuula robot vacuum installer";

    package = lib.mkOption {
      type = lib.types.package;
      default = self.packages.${pkgs.stdenv.hostPlatform.system}.vacuula-installer;
      defaultText = lib.literalExpression "vacuula.packages.${pkgs.stdenv.hostPlatform.system}.vacuula-installer";
      description = "The Vacuula installer package.";
    };

    users = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [];
      example = ["vacuula"];
      description = "Users added to the dialout group for Gen3 serial access.";
    };
  };

  config = lib.mkIf cfg.enable {
    environment.systemPackages = [cfg.package];

    services.udev.packages = [cfg.package];

    users.users = lib.genAttrs cfg.users (_: {
      extraGroups = ["dialout"];
    });
  };
}
