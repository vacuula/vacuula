{
  description = "Vacuula server and installer for Neato robot vacuums";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = {
    self,
    nixpkgs,
  }: let
    systems = ["x86_64-linux" "aarch64-linux"];
    forAllSystems = nixpkgs.lib.genAttrs systems;
    pkgsFor = system:
      import nixpkgs {
        inherit system;
        overlays = [self.overlays.default];
      };

    serverModule = import ./nix/modules/server.nix;
    installerModule = import ./nix/modules/installer.nix {inherit self;};
  in {
    overlays.default = final: _prev: {
      vacuula-installer = final.callPackage ./nix/installer.nix {};
      vacuula-server = final.callPackage ./nix/server-image.nix {};
    };

    packages = forAllSystems (system: let
      pkgs = pkgsFor system;
    in {
      inherit (pkgs) vacuula-installer vacuula-server;
      default = pkgs.vacuula-installer;
    });

    apps = forAllSystems (system: {
      vacuula-installer = {
        type = "app";
        program = "${self.packages.${system}.vacuula-installer}/bin/vacuula-installer";
        meta.description = "Launch the Vacuula installer";
      };
    });

    nixosModules = {
      vacuula-server = serverModule;
      vacuula-installer = installerModule;
      default = serverModule;
    };

    formatter = forAllSystems (system: nixpkgs.legacyPackages.${system}.alejandra);
  };
}
