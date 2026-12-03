# Eval checks for the exported NixOS module. Linux only: they evaluate the module in a minimal
# nixosSystem and assert on the result. No VM tests.
{ self, nixpkgs, system }:
let
  pkgs = import nixpkgs { inherit system; };
  lib = pkgs.lib;

  # Synthetic values only.
  nixos = nixpkgs.lib.nixosSystem {
    modules = [
      self.nixosModules.ingest
      {
        nixpkgs.hostPlatform = system;
        system.stateVersion = "25.05";
        boot.loader.grub.enable = false;
        fileSystems."/" = { device = "none"; fsType = "tmpfs"; };
        users.users.testuser = { isNormalUser = true; group = "testuser"; };
        users.groups.testuser = { };
        services.restic.backups.home = {
          repository = "/tmp/synthetic-repo";
          paths = [ "/var/lib/synthetic-existing" ];
          passwordFile = "/etc/synthetic-restic-password";
        };
        services.bdongle-ingest = {
          enable = true;
          user = "testuser";
          time = "03:30";
          hosts.alpha = { };
          hosts.beta.maxSilentNights = 3;
          hosts.cortex.pull = "ssh://cortex";
          hosts.dongle.pull = "local";
          slackWebhookFile = "/etc/bdongle/synthetic-webhook";
        };
      }
    ];
  };
  nixosNull = nixos.extendModules {
    modules = [{
      services.bdongle-ingest.slackWebhookFile = lib.mkForce null;
      services.bdongle-ingest.resticBackup = lib.mkForce null;
    }];
  };
  nixosNoPull = nixos.extendModules {
    modules = [{
      services.bdongle-ingest.hosts = lib.mkForce {
        alpha = { };
        beta.maxSilentNights = 3;
      };
    }];
  };
  nixosBadPull = nixos.extendModules {
    modules = [{ services.bdongle-ingest.hosts.bad.pull = "ftp://x"; }];
  };
  # Evaluates the pull timer's OnCalendar for a pullTimes value; fails at eval for a bad one.
  pullTimesEval = v:
    (nixos.extendModules { modules = [{ services.bdongle-ingest.pullTimes = v; }]; })
      .config.systemd.timers.bdongle-pull.timerConfig.OnCalendar;
  pullTimesOk = v: (builtins.tryEval (builtins.deepSeq (pullTimesEval v) (pullTimesEval v))).success;
  c = nixos.config;
  ingestUnit = c.systemd.services.bdongle-ingest;
  ingestOrdering = lib.concatMap (a: lib.toList (ingestUnit.${a} or [ ])) [ "requires" "requisite" "bindsTo" "partOf" ];
  cNoPull = nixosNoPull.config;
  pullSvc = c.systemd.services.bdongle-pull;
  pullExecs = lib.toList pullSvc.serviceConfig.ExecStart;
  pullTimer = c.systemd.timers.bdongle-pull.timerConfig;
  badPullText = nixosBadPull.config.environment.etc."bdongle/config.toml".text;
  cNull = nixosNull.config;
  svc = c.systemd.services.bdongle-ingest;
  alertSvc = c.systemd.services."bdongle-alert@";
  execStarts = lib.toList svc.serviceConfig.ExecStart;
  configText = c.environment.etc."bdongle/config.toml".text;
  configTextNull = cNull.environment.etc."bdongle/config.toml".text;

  has = needle: hay: lib.hasInfix needle hay;
  verify = name: asserts:
    let failed = lib.filter (a: !a.ok) asserts; in
    if failed == [ ] then pkgs.runCommand name { } "touch $out"
    else throw "${name} failed: ${lib.concatMapStringsSep ", " (a: a.name) failed}";
  t = name: ok: { inherit name ok; };
in
{
  # A broken package build fails flake check.
  package = self.packages.${system}.bdongle;

  nixos-ingest = verify "nixos-ingest" [
    (t "timer OnCalendar" (c.systemd.timers.bdongle-ingest.timerConfig.OnCalendar == "*-*-* 03:30:00"))
    (t "timer Persistent" (c.systemd.timers.bdongle-ingest.timerConfig.Persistent == true))
    (t "service user" (svc.serviceConfig.User == "testuser"))
    (t "oneshot" (svc.serviceConfig.Type == "oneshot"))
    (t "migrate then ingest" (
      lib.length execStarts == 2
      && has "bdongle db migrate" (lib.elemAt execStarts 0)
      && has "bdongle ingest" (lib.elemAt execStarts 1)))
    (t "alert unit runs bdongle alert" (has "bdongle alert" (toString alertSvc.serviceConfig.ExecStart)))
    (t "alert unit user" (alertSvc.serviceConfig.User == "testuser"))
    (t "alert unit oneshot" (alertSvc.serviceConfig.Type == "oneshot"))
    (t "alert unit has no timer" (!(c.systemd.timers ? "bdongle-alert@")))
    (t "ingest OnSuccess alert" (lib.toList svc.unitConfig.OnSuccess == [ "bdongle-alert@success.service" ]))
    (t "ingest OnFailure alert" (lib.toList svc.unitConfig.OnFailure == [ "bdongle-alert@failure.service" ]))
    (t "alert unit after postgres and network" (
      lib.all (u: lib.elem u alertSvc.after) [ "postgresql.service" "network-online.target" ]))
    (t "alert unit wants postgres and network" (
      lib.all (u: lib.elem u alertSvc.wants) [ "postgresql.service" "network-online.target" ]))
    (t "ingest has no ExecStopPost" (!(svc.serviceConfig ? ExecStopPost)))
    (t "alert unit LoadCredential" (
      lib.toList alertSvc.serviceConfig.LoadCredential == [ "slack-webhook:/etc/bdongle/synthetic-webhook" ]))
    (t "ingest has no LoadCredential" (!(svc.serviceConfig ? LoadCredential)))
    (t "snake_case key" (has "max_silent_nights = 3" configText))
    (t "no camelCase key" (!has "maxSilentNights" configText))
    (t "hosts tables" (has "[hosts.alpha]" configText && has "[hosts.beta]" configText))
    (t "webhook credential key present" (has "slack_webhook_credential = \"slack-webhook\"" configText))
    (t "webhook file key absent when set" (!has "slack_webhook_file" configText))
    (t "webhook keys omitted when null" (
      !has "slack_webhook_file" configTextNull && !has "slack_webhook_credential" configTextNull))
    (t "LoadCredential absent when null" (!(cNull.systemd.services."bdongle-alert@".serviceConfig ? LoadCredential)))
    (t "restic keeps existing and adds archive" (
      lib.elem "/var/lib/braindongle/archive" c.services.restic.backups.home.paths
      && lib.elem "/var/lib/synthetic-existing" c.services.restic.backups.home.paths))
    (t "restic untouched when null" (!lib.elem "/var/lib/braindongle/archive" cNull.services.restic.backups.home.paths))
    (t "tmpfiles inbox and archive" (
      lib.elem "d /var/lib/braindongle/inbox 0700 testuser testuser -" c.systemd.tmpfiles.rules
      && lib.elem "d /var/lib/braindongle/archive 0700 testuser testuser -" c.systemd.tmpfiles.rules))
    (t "after postgres and network" (
      lib.all (u: lib.elem u svc.after) [ "postgresql.service" "network-online.target" ]))
    (t "wants postgres and network" (
      lib.all (u: lib.elem u svc.wants) [ "postgresql.service" "network-online.target" ]))
    (t "bdongle in systemPackages" (lib.any (p: (p.pname or "") == "bdongle") c.environment.systemPackages))
    (t "pull service oneshot as user" (pullSvc.serviceConfig.Type == "oneshot" && pullSvc.serviceConfig.User == "testuser"))
    (t "pull migrate then pull --all" (
      lib.length pullExecs == 2
      && has "bdongle db migrate" (lib.elemAt pullExecs 0)
      && has "bdongle pull --all" (lib.elemAt pullExecs 1)))
    (t "pull after and wants postgres and network" (
      lib.all (u: lib.elem u pullSvc.after && lib.elem u pullSvc.wants) [ "postgresql.service" "network-online.target" ]))
    (t "pull timer OnCalendar" (pullTimer.OnCalendar == "*-*-* 01..06:00:00"))
    (t "pull timer Persistent" (pullTimer.Persistent == true))
    (t "pull timer wantedBy timers.target" (lib.elem "timers.target" c.systemd.timers.bdongle-pull.wantedBy))
    (t "ssh pull rendered under its host" (has "[hosts.cortex]\nmax_silent_nights = 1\npull = \"ssh://cortex\"\n" configText))
    (t "local pull rendered under its host" (has "[hosts.dongle]\nmax_silent_nights = 1\npull = \"local\"\n" configText))
    (t "no pull key for a host without pull" (!has "[hosts.alpha]\nmax_silent_nights = 1\npull" configText))
    (t "no pull service when no host pulls" (!(cNoPull.systemd.services ? bdongle-pull)))
    (t "no pull timer when no host pulls" (!(cNoPull.systemd.timers ? bdongle-pull)))
    (t "ingest not tied to pull when none pull" (
      !lib.elem "bdongle-pull.service" cNoPull.systemd.services.bdongle-ingest.after
      && !lib.elem "bdongle-pull.service" cNoPull.systemd.services.bdongle-ingest.wants))
    (t "bad pull value fails at eval" (!(builtins.tryEval (builtins.deepSeq badPullText badPullText)).success))
    (t "pullTimes accepts range and single time" (
      pullTimesOk "01..06:00" && pullTimesOk "03:00" && pullTimesOk "01..06:30"))
    (t "pullTimes rejects bad values" (!pullTimesOk "1-6:00" && !pullTimesOk ""))
    (t "pull service has no DynamicUser" (!(pullSvc.serviceConfig.DynamicUser or false)))
    (t "pull service does not hide home" (
      !(pullSvc.serviceConfig.ProtectHome or false) && !(pullSvc.serviceConfig.PrivateTmp or false)))
    (t "ingest only wants pull, never requires it" (
      !lib.elem "bdongle-pull.service" ingestOrdering))
    (t "ingest wants and is after pull" (
      lib.elem "bdongle-pull.service" svc.after && lib.elem "bdongle-pull.service" svc.wants))
  ];
}
