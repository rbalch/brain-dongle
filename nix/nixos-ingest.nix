# NixOS module: nightly `bdongle db migrate`, `ingest` and `alert` on brain-dongle.
# Imported as inputs.braindongle.nixosModules.default, like ouija.
self:
{ config, lib, pkgs, ... }:
let
  cfg = config.services.bdongle-ingest;
  bdongle = self.packages.${pkgs.stdenv.hostPlatform.system}.bdongle;
  group = config.users.users.${cfg.user}.group;
  exe = "${bdongle}/bin/bdongle";

  # Strings go through toJSON: a JSON string is a valid TOML basic string for these values.
  q = builtins.toJSON;
  key = name: if builtins.match "[A-Za-z0-9_-]+" name != null then name else q name;
  hostTables = lib.concatStrings (lib.mapAttrsToList
    (name: h: ''

      [hosts.${key name}]
      max_silent_nights = ${toString h.maxSilentNights}
    '')
    cfg.hosts);
  configText = ''
    inbox = ${q cfg.inbox}
    archive = ${q cfg.archive}
  ''
  + lib.optionalString (cfg.slackWebhookFile != null) ''
    slack_webhook_credential = "slack-webhook"
  ''
  + hostTables;
in
{
  options.services.bdongle-ingest = {
    enable = lib.mkEnableOption "the nightly bdongle ingest job";
    user = lib.mkOption {
      type = lib.types.str;
      default = "ryan";
      description = "User the job runs as; owns the inbox and archive.";
    };
    time = lib.mkOption {
      type = lib.types.strMatching "([01][0-9]|2[0-3]):[0-5][0-9]";
      default = "03:00";
      description = "Local time of day (HH:MM) to run.";
    };
    hosts = lib.mkOption {
      type = lib.types.attrsOf (lib.types.submodule {
        options.maxSilentNights = lib.mkOption {
          type = lib.types.ints.unsigned;
          default = 1;
          description = "Nights without a heartbeat before alerting.";
        };
      });
      default = { };
      description = "Hosts expected to ship, by name.";
    };
    slackWebhookFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = ''
        Path to a root-owned 0600 file holding the Slack webhook URL. systemd reads it as root and
        passes it to the alert unit only, with LoadCredential. While that unit runs (a few seconds
        nightly), other processes of the same user may be able to read its credentials directory.
        Never read at eval time.
      '';
    };
    resticBackup = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = "home";
      description = ''
        Name of a services.restic.backups entry that gets the archive added to its paths, or null.
        The module does not check that the backup exists (testing for it recurses infinitely).
      '';
    };
    inbox = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/braindongle/inbox";
      description = "Where shippers rsync to.";
    };
    archive = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/braindongle/archive";
      description = "Where ingest keeps raw files.";
    };
  };

  config = lib.mkIf cfg.enable (lib.mkMerge [
    {
    environment.systemPackages = [ bdongle ];
    environment.etc."bdongle/config.toml".text = configText;

    systemd.tmpfiles.rules = [
      "d /var/lib/braindongle 0755 ${cfg.user} ${group} -"
      "d ${cfg.inbox} 0700 ${cfg.user} ${group} -"
      "d ${cfg.archive} 0700 ${cfg.user} ${group} -"
    ];

    systemd.services.bdongle-ingest = {
      description = "Ingest the braindongle inbox into Postgres";
      after = [ "postgresql.service" "network-online.target" ];
      wants = [ "postgresql.service" "network-online.target" ];
      serviceConfig = {
        Type = "oneshot";
        User = cfg.user;
        ExecStart = [ "${exe} db migrate" "${exe} ingest" ];
      };
      # Alert runs whether or not ingest succeeded, so a failed night still alerts. It is its own
      # unit because ExecStopPost has no $CREDENTIALS_DIRECTORY.
      # A template: with both directives on one target, systemd 262 sets no MONITOR_* variables.
      onSuccess = [ "bdongle-alert@success.service" ];
      onFailure = [ "bdongle-alert@failure.service" ];
    };

    systemd.services."bdongle-alert@" = {
      description = "Check braindongle health and post alerts to Slack";
      after = [ "postgresql.service" "network-online.target" ];
      wants = [ "postgresql.service" "network-online.target" ];
      serviceConfig = {
        Type = "oneshot";
        User = cfg.user;
        ExecStart = "${exe} alert";
      } // lib.optionalAttrs (cfg.slackWebhookFile != null) {
        LoadCredential = "slack-webhook:${cfg.slackWebhookFile}";
      };
    };

    systemd.timers.bdongle-ingest = {
      description = "Nightly bdongle ingest";
      wantedBy = [ "timers.target" ];
      timerConfig = {
        OnCalendar = "*-*-* ${cfg.time}:00";
        Persistent = true;
      };
    };
    }
    (lib.mkIf (cfg.resticBackup != null) {
      services.restic.backups.${cfg.resticBackup}.paths = [ cfg.archive ];
    })
  ]);
}
