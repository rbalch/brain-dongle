# Eval checks for the exported modules. Linux only: they evaluate the modules in a minimal
# nixosSystem / homeManagerConfiguration and assert on the result. No VM tests.
{ self, nixpkgs, home-manager, system }:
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
  c = nixos.config;
  cNull = nixosNull.config;
  svc = c.systemd.services.bdongle-ingest;
  execStarts = lib.toList svc.serviceConfig.ExecStart;
  configText = c.environment.etc."bdongle/config.toml".text;
  configTextNull = cNull.environment.etc."bdongle/config.toml".text;

  hmWith = shipper: home-manager.lib.homeManagerConfiguration {
    inherit pkgs;
    modules = [
      self.homeManagerModules.shipper
      {
        home.username = "testuser";
        home.homeDirectory = "/home/testuser";
        home.stateVersion = "25.05";
        services.bdongle-ship = shipper;
      }
    ];
  };
  hm = hmWith {
    enable = true;
    dest = "testuser@synthetic-host:/var/lib/braindongle/inbox/%h/$SYNTH";
    host = "alpha";
    time = "02:15";
    sources = {
      claude = "/home/testuser/.claude/projects";
      atuin = "/home/testuser/.local/share/atuin/history.db";
    };
  };
  h = hm.config;
  hmUnit = h.systemd.user.services.bdongle-ship;
  hmExec = toString hmUnit.Service.ExecStart;

  # A bad source name must fail at eval.
  badSource = (hmWith {
    enable = true;
    dest = "x:y";
    sources.bogus = "/nope";
  }).config.systemd.user.services.bdongle-ship.Service.ExecStart;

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
    (t "alert in ExecStopPost" (has "bdongle alert" (toString svc.serviceConfig.ExecStopPost)))
    (t "snake_case key" (has "max_silent_nights = 3" configText))
    (t "no camelCase key" (!has "maxSilentNights" configText))
    (t "hosts tables" (has "[hosts.alpha]" configText && has "[hosts.beta]" configText))
    (t "webhook path present" (has "slack_webhook_file = \"/etc/bdongle/synthetic-webhook\"" configText))
    (t "webhook key omitted when null" (!has "slack_webhook_file" configTextNull))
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
  ];

  hm-shipper = verify "hm-shipper" [
    (t "timer OnCalendar" (h.systemd.user.timers.bdongle-ship.Timer.OnCalendar == "*-*-* 02:15:00"))
    (t "timer Persistent" (h.systemd.user.timers.bdongle-ship.Timer.Persistent == true))
    (t "oneshot" (hmUnit.Service.Type == "oneshot"))
    (t "ship command" (has "bdongle ship" hmExec && has "--dest" hmExec && has "--host alpha" hmExec))
    (t "source flags" (
      has "--source 'claude=/home/testuser/.claude/projects'" hmExec
      && has "--source 'atuin=/home/testuser/.local/share/atuin/history.db'" hmExec))
    (t "systemd specifiers escaped" (has "inbox/%%h/$$SYNTH" hmExec))
    (t "rsync on PATH" (has "rsync" (toString hmUnit.Service.Environment)))
    (t "bad source name fails at eval" (!(builtins.tryEval (builtins.deepSeq badSource badSource)).success))
  ];
}
