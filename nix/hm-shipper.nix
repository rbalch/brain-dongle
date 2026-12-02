# Home Manager module: a nightly `bdongle ship` on every host. Imported as
# inputs.braindongle.homeManagerModules.default, like ouija.
self:
{ config, lib, pkgs, ... }:
let
  cfg = config.services.bdongle-ship;
  bdongle = self.packages.${pkgs.stdenv.hostPlatform.system}.bdongle;

  args = [ "ship" "--dest" cfg.dest ]
    ++ lib.optionals (cfg.host != null) [ "--host" cfg.host ]
    ++ lib.concatLists (lib.mapAttrsToList (name: path: [ "--source" "${name}=${path}" ]) cfg.sources);

  # systemd expands % specifiers and $ variables in ExecStart after shell-style splitting.
  unit = lib.replaceStrings [ "%" "$" ] [ "%%" "$$" ];

  # bdongle ship needs rsync >= 3.2.3 (--mkpath); macOS ships 2.6.9, so put Nix rsync
  # (and ssh) first on the service PATH.
  path = lib.makeBinPath [ pkgs.rsync pkgs.openssh ];

  timeMatch = builtins.match "([01][0-9]|2[0-3]):([0-5][0-9])" cfg.time;
  hour = lib.toIntBase10 (builtins.elemAt timeMatch 0);
  minute = lib.toIntBase10 (builtins.elemAt timeMatch 1);
  log = "${config.home.homeDirectory}/Library/Logs/bdongle-ship.log";
in
{
  options.services.bdongle-ship = {
    enable = lib.mkEnableOption "the nightly bdongle ship job";
    dest = lib.mkOption {
      type = lib.types.str;
      example = "user@brain-dongle:/var/lib/braindongle/inbox";
      description = "rsync target for the inbox.";
    };
    host = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = "Host name for the inbox directory (default: short hostname).";
    };
    sources = lib.mkOption {
      type = lib.types.addCheck (lib.types.attrsOf lib.types.str)
        (s: lib.all (n: lib.elem n [ "claude" "codex" "pi" "atuin" ]) (lib.attrNames s));
      default = { };
      description = "Source path overrides. Names are limited to claude, codex, pi and atuin.";
    };
    time = lib.mkOption {
      type = lib.types.strMatching "([01][0-9]|2[0-3]):[0-5][0-9]";
      default = "01:00";
      description = "Local time of day (HH:MM) to run.";
    };
  };

  config = lib.mkIf cfg.enable (lib.mkMerge [
    (lib.mkIf pkgs.stdenv.hostPlatform.isLinux {
      systemd.user.services.bdongle-ship = {
        Unit.Description = "Ship agent transcripts and shell history to the braindongle inbox";
        Service = {
          Type = "oneshot";
          Environment = [ "PATH=${path}:/run/current-system/sw/bin" ];
          ExecStart = "${bdongle}/bin/bdongle ${lib.escapeShellArgs (map unit args)}";
        };
      };
      systemd.user.timers.bdongle-ship = {
        Unit.Description = "Nightly bdongle ship";
        Timer = {
          OnCalendar = "*-*-* ${cfg.time}:00";
          Persistent = true;
        };
        Install.WantedBy = [ "timers.target" ];
      };
    })

    # Eval-only: no check covers this branch (CI is x86_64-linux). Unverified until a darwin host builds it.
    (lib.mkIf pkgs.stdenv.hostPlatform.isDarwin {
      launchd.agents.bdongle-ship = {
        enable = true;
        config = {
          ProgramArguments = [ "${bdongle}/bin/bdongle" ] ++ args;
          StartCalendarInterval = [{ Hour = hour; Minute = minute; }];
          EnvironmentVariables.PATH = "${path}:/usr/bin:/bin";
          StandardOutPath = log;
          StandardErrorPath = log;
        };
      };
    })
  ]);
}
