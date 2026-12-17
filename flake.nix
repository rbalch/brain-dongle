{
  # brain-dongle: the code for braindongle (collector, ingest, parsers, bdongle CLI,
  # MCP server). Project context lives one level up, in ../AGENTS.md and ../docs/.
  #
  # This flake exports the bdongle package, the NixOS module ~/code/nixos imports for
  # pull and ingest on brain-dongle (same pattern as ouija), and the dev shell.
  #
  # Add every tool the project calls outside uv to `packages`. Never install a tool
  # any other way.
  description = "brain-dongle dev shell";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "aarch64-darwin" "aarch64-linux" "x86_64-linux" ];
      linuxSystems = [ "aarch64-linux" "x86_64-linux" ];
      forAllSystems = f: nixpkgs.lib.genAttrs systems (system: f (import nixpkgs { inherit system; }));
    in
    {
      packages = forAllSystems (pkgs: rec {
        bdongle = pkgs.callPackage ./nix/package.nix {
          sourceDate = self.lastModifiedDate or null;
          shortRev = self.shortRev or null;
        };
        default = bdongle;
      });

      nixosModules.ingest = import ./nix/nixos-ingest.nix self;
      nixosModules.default = self.nixosModules.ingest;

      checks = nixpkgs.lib.genAttrs linuxSystems (system:
        import ./nix/checks.nix { inherit self nixpkgs system; });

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
            # tests/pi_extension_test.mjs runs the pi extension (strips types itself).
            nodejs_24
          ] ++ lib.optionals stdenv.isLinux [ tailscale iproute2 ];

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
