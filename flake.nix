{
  # brain-dongle: the code for braindongle (collector, ingest, parsers, bdongle CLI,
  # MCP server). Project context lives one level up, in ../AGENTS.md and ../docs/.
  #
  # Today this flake only provides the dev shell. Later it will also export the
  # modules ~/code/nixos imports: a Home Manager module for the per-host shipper
  # and a NixOS module for ingest on brain-dongle (same pattern as ouija).
  #
  # Add every tool the project calls outside uv to `packages`. Never install a tool
  # any other way.
  description = "brain-dongle dev shell";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  inputs.home-manager = {
    url = "github:nix-community/home-manager";
    inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs = { self, nixpkgs, home-manager }:
    let
      systems = [ "aarch64-darwin" "aarch64-linux" "x86_64-linux" ];
      linuxSystems = [ "aarch64-linux" "x86_64-linux" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f (import nixpkgs { inherit system; }));
    in
    {
      packages = forAllSystems (pkgs: rec {
        bdongle = pkgs.callPackage ./nix/package.nix { };
        default = bdongle;
      });

      nixosModules.ingest = import ./nix/nixos-ingest.nix self;
      nixosModules.default = self.nixosModules.ingest;
      homeManagerModules.shipper = import ./nix/hm-shipper.nix self;
      homeManagerModules.default = self.homeManagerModules.shipper;

      checks = nixpkgs.lib.genAttrs linuxSystems (system:
        import ./nix/checks.nix { inherit self nixpkgs home-manager system; });

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = with pkgs; [
            python313
            uv
            git
            gh
            gnumake
            # psql client for the braindongle database on brain-dongle
            # (server: ~/code/nixos/hosts/brain-dongle/postgres.nix).
            postgresql_18
            rsync
            sqlite
            jq
          ];

          # Nix owns the interpreter; uv never downloads its own, so the shell and
          # pyproject's requires-python agree on one Python.
          env = {
            UV_PYTHON = "${pkgs.python313}/bin/python3.13";
            UV_PYTHON_DOWNLOADS = "never";
          };
        };
      });
    };
}
