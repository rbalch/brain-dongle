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
          hosts.cortex.skip = [ "* * * * sat,sun" ];
          hosts.dongle.pull = "local";
          secretsFile = "/etc/bdongle/synthetic-secrets.toml";
          slackChannel = "CFAKE00001";
          slackAllowedUsers = [ "UFAKEUSER1" ];
        };
      }
    ];
  };
  nixosNull = nixos.extendModules {
    modules = [{
      services.bdongle-ingest.secretsFile = lib.mkForce null;
      services.bdongle-ingest.slackChannel = lib.mkForce null;
      services.bdongle-ingest.resticBackup = lib.mkForce null;
    }];
  };
  nixosNoUsers = nixos.extendModules {
    modules = [{ services.bdongle-ingest.slackAllowedUsers = lib.mkForce [ ]; }];
  };
  nixosBadUser = nixos.extendModules {
    modules = [{ services.bdongle-ingest.slackAllowedUsers = lib.mkForce [ "ryan" ]; }];
  };
  nixosNoPull = nixos.extendModules {
    modules = [{
      services.bdongle-ingest.hosts = lib.mkForce {
        alpha = { };
        beta.maxSilentNights = 3;
      };
    }];
  };
  nixosBadChannel = nixos.extendModules {
    modules = [{ services.bdongle-ingest.slackChannel = lib.mkForce "general"; }];
  };
  nixosBadPull = nixos.extendModules {
    modules = [{ services.bdongle-ingest.hosts.bad.pull = "ftp://x"; }];
  };
  nixosEmbed = nixos.extendModules {
    modules = [{
      services.bdongle-ingest.embedUrl = "http://embed.invalid:8082/v1/";
      services.bdongle-ingest.embedModel = "synthetic-embed";
    }];
  };
  decisionConfig = attrs: (nixos.extendModules {
    modules = [{ services.bdongle-ingest = attrs; }];
  }).config;
  decision = decisionConfig {
    decisionUrl = "http://decision.invalid:8082/";
    decisionModel = "synthetic-model";
  };
  readiness = decisionConfig {
    codeRyanUrl = "http://127.0.0.1:8124";
    codeRyanModel = "synthetic-code-ryan-v2";
    trainDoctor = {
      sshHost = "synthetic-spark";
      workDir = "/scratch/synthetic";
      bf16Dir = "/checkpoints/synthetic";
      bf16Fingerprint = lib.concatStrings (lib.replicate 64 "a");
      decisionPort = 8123;
      nvfp4Model = "synthetic-nvfp4-v1";
      trainingTool = "synthetic-trainer";
      converter = "synthetic-converter";
      recoveryUnit = "synthetic-inkling.service";
      minSharedMemoryBytes = 50000000000;
      minFreeDiskBytes = 100000000000;
    };
  };
  readinessText = builtins.fromTOML readiness.environment.etc."bdongle/config.toml".text;
  screening = decisionConfig {
    decisionUrl = "http://127.0.0.1:8082";
    decisionModel = "synthetic-model";
    decisionScreen = true;
  };
  screeningTop = lib.head (lib.splitString "[hosts." screening.environment.etc."bdongle/config.toml".text);
  decisionTop = lib.head (lib.splitString "[hosts." decision.environment.etc."bdongle/config.toml".text);
  approvals = decisionConfig {
    approvals = true;
    decisionUrl = "http://127.0.0.1:8082";
    decisionModel = "synthetic-model";
  };
  tailnetApproval = decisionConfig {
    serve = true;
    approvals = true;
    approvalTailscalePeer = "synthetic-peer-a";
    decisionUrl = "http://model.test:8082";
    decisionModel = "synthetic-model";
  };
  liveBase = {
    serve = true;
    approvals = true;
    approvalClickEvidence = true;
    approvalsLive = true;
    decisionModel = "synthetic-model";
  };
  liveLan = decisionConfig (liveBase // {
    decisionUrl = "http://192.168.1.2:8080";
    allowInsecureApprovalTransport = true;
  });
  liveTls = decisionConfig (liveBase // { decisionUrl = "https://model.test:8080"; });
  livePeer = decisionConfig (liveBase // {
    decisionUrl = "http://model.test:8080";
    approvalTailscalePeer = "synthetic-peer-a";
  });
  clickEvidence = decisionConfig {
    approvals = true;
    approvalClickEvidence = true;
    decisionUrl = "http://127.0.0.1:8082";
    decisionModel = "synthetic-model";
  };
  clickEvidenceText = clickEvidence.environment.etc."bdongle/config.toml".text;
  approvalsText = approvals.environment.etc."bdongle/config.toml".text;
  nixosEmbedTime = nixosEmbed.extendModules {
    modules = [{ services.bdongle-ingest.embedTime = "05:30"; }];
  };
  nixosBadEmbedUrl = nixos.extendModules {
    modules = [{ services.bdongle-ingest.embedUrl = "ftp://x"; }];
  };
  nixosHalfEmbed = nixos.extendModules {
    modules = [{ services.bdongle-ingest.embedUrl = "http://embed.invalid:8082/v1/"; }];
  };
  nixosModelOnly = nixos.extendModules {
    modules = [{ services.bdongle-ingest.embedModel = "synthetic-embed"; }];
  };
  nixosDream = nixosEmbed.extendModules {
    modules = [{
      services.bdongle-ingest.llmUrl = "http://llm.invalid:8081/v1/";
      services.bdongle-ingest.llmModel = "synthetic-llm";
    }];
  };
  nightly = (nixosDream.extendModules {
    modules = [{
      services.bdongle-ingest = {
        decisionNightly = true;
        decisionUrl = "http://127.0.0.1:8082";
        decisionModel = "synthetic-model";
      };
    }];
  }).config;
  nightlyTop = lib.head (lib.splitString "[hosts." nightly.environment.etc."bdongle/config.toml".text);
  nixosDreamTimes = nixosDream.extendModules {
    modules = [{
      services.bdongle-ingest.dreamTime = "05:00";
      services.bdongle-ingest.dreamUntil = "06:30";
    }];
  };
  nixosDreamNull = nixosNull.extendModules {
    modules = [{
      services.bdongle-ingest.embedUrl = "http://embed.invalid:8082/v1/";
      services.bdongle-ingest.embedModel = "synthetic-embed";
      services.bdongle-ingest.llmUrl = "http://llm.invalid:8081/v1/";
      services.bdongle-ingest.llmModel = "synthetic-llm";
    }];
  };
  nixosLlmUrlOnly = nixosEmbed.extendModules {
    modules = [{ services.bdongle-ingest.llmUrl = "http://llm.invalid:8081/v1/"; }];
  };
  nixosLlmModelOnly = nixosEmbed.extendModules {
    modules = [{ services.bdongle-ingest.llmModel = "synthetic-llm"; }];
  };
  nixosLlmNoEmbed = nixos.extendModules {
    modules = [{
      services.bdongle-ingest.llmUrl = "http://llm.invalid:8081/v1/";
      services.bdongle-ingest.llmModel = "synthetic-llm";
    }];
  };
  nixosJudge = nixosDream.extendModules {
    modules = [{ services.bdongle-ingest.judge = true; }];
  };
  nixosJudgeNoLlm = nixos.extendModules {
    modules = [{ services.bdongle-ingest.judge = true; }];
  };
  nixosServe = nixos.extendModules {
    modules = [{ services.bdongle-ingest.serve = true; }];
  };
  nixosServeNull = nixosNull.extendModules {
    modules = [{ services.bdongle-ingest.serve = true; }];
  };
  # Evaluates the dream unit for a dreamTime/dreamUntil value; fails at eval for a bad one.
  dreamEval = attr: v:
    let u = (nixosDream.extendModules { modules = [{ services.bdongle-ingest.${attr} = v; }]; }).config.systemd;
    in u.timers.bdongle-dream.timerConfig.OnCalendar + toString u.services.bdongle-dream.serviceConfig.ExecStart;
  dreamOk = attr: v: (builtins.tryEval (builtins.deepSeq (dreamEval attr v) (dreamEval attr v))).success;
  cDream = nixosDream.config;
  dreamSvc = cDream.systemd.services.bdongle-dream;
  dreamTimer = cDream.systemd.timers.bdongle-dream;
  recapSvc = cDream.systemd.services.bdongle-recap;
  dreamText = cDream.environment.etc."bdongle/config.toml".text;
  cServe = nixosServe.config;
  serveSvc = cServe.systemd.services.bdongle-serve;
  changedServe = (nixosServe.extendModules {
    modules = [{ services.bdongle-ingest = {
      decisionUrl = "https://synthetic.example.test";
      decisionModel = "synthetic-model";
    }; }];
  }).config;
  serveText = cServe.environment.etc."bdongle/config.toml".text;
  serveTop = lib.head (lib.splitString "[hosts." serveText);
  failingServeToken = cfg: lib.filter (a: lib.hasInfix "serve_token" a.message) (failing cfg);
  failing = cfg: lib.filter (a: !a.assertion) cfg.assertions;
  failingLlmPairing = cfg: lib.filter
    (a: lib.hasInfix "llmUrl" a.message && lib.hasInfix "llmModel" a.message && !lib.hasInfix "embedUrl" a.message)
    (failing cfg);
  failingJudge = cfg: lib.filter (a: lib.hasInfix "judge" a.message) (failing cfg);
  judgeText = nixosJudge.config.environment.etc."bdongle/config.toml".text;
  failingLlmNeedsEmbed = cfg: lib.filter
    (a: lib.hasInfix "llmUrl" a.message && lib.hasInfix "embedUrl" a.message && !lib.hasInfix "llmModel" a.message)
    (failing cfg);
  svcShape = u: { inherit (u) serviceConfig unitConfig after wants; };
  timerShape = u: { inherit (u) timerConfig wantedBy; };
  sameUnits = a: b:
    lib.all (n: svcShape a.systemd.services.${n} == svcShape b.systemd.services.${n})
      [ "bdongle-ingest" "bdongle-embed" "bdongle-alert@" "bdongle-pull" ]
    && lib.all (n: timerShape a.systemd.timers.${n} == timerShape b.systemd.timers.${n})
      [ "bdongle-ingest" "bdongle-embed" "bdongle-pull" ];
  # Evaluates the embed timer's OnCalendar for an embedTime value; fails at eval for a bad one.
  embedTimeEval = v:
    (nixosEmbed.extendModules { modules = [{ services.bdongle-ingest.embedTime = v; }]; })
      .config.systemd.timers.bdongle-embed.timerConfig.OnCalendar;
  embedTimeOk = v: (builtins.tryEval (builtins.deepSeq (embedTimeEval v) (embedTimeEval v))).success;
  # Evaluates the pull timer's OnCalendar for a pullTimes value; fails at eval for a bad one.
  pullTimesEval = v:
    (nixos.extendModules { modules = [{ services.bdongle-ingest.pullTimes = v; }]; })
      .config.systemd.timers.bdongle-pull.timerConfig.OnCalendar;
  pullTimesOk = v: (builtins.tryEval (builtins.deepSeq (pullTimesEval v) (pullTimesEval v))).success;
  c = nixos.config;
  cEmbed = nixosEmbed.config;
  embedSvc = cEmbed.systemd.services.bdongle-embed;
  embedTimer = cEmbed.systemd.timers.bdongle-embed.timerConfig;
  embedText = cEmbed.environment.etc."bdongle/config.toml".text;
  badEmbedText = nixosBadEmbedUrl.config.environment.etc."bdongle/config.toml".text;
  # Assertions are only enforced when system.build.toplevel is evaluated, so read the list itself.
  # Messages are read only for failing entries: nixpkgs' own passing entries have messages that throw.
  failingEmbedPairing = cfg: lib.filter
    (a: lib.hasInfix "embedUrl" a.message && lib.hasInfix "embedModel" a.message)
    (lib.filter (a: !a.assertion) cfg.assertions);
  noPractice = decisionConfig { practiceCollect = false; };
  practice = c.systemd.services.bdongle-practice-collect;
  ingestUnit = c.systemd.services.bdongle-ingest;
  ingestOrdering = lib.concatMap (a: lib.toList (ingestUnit.${a} or [ ])) [ "requires" "requisite" "bindsTo" "partOf" ];
  cNoPull = nixosNoPull.config;
  pullSvc = c.systemd.services.bdongle-pull;
  pullExecs = lib.toList pullSvc.serviceConfig.ExecStart;
  pullTimer = c.systemd.timers.bdongle-pull.timerConfig;
  badChannelText = nixosBadChannel.config.environment.etc."bdongle/config.toml".text;
  badPullText = nixosBadPull.config.environment.etc."bdongle/config.toml".text;
  badUserText = nixosBadUser.config.environment.etc."bdongle/config.toml".text;
  cNoUsers = nixosNoUsers.config;
  slackSvc = c.systemd.services.bdongle-slack;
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
  version-stamps = let
    mk = sourceDate: shortRev: pkgs.callPackage ./package.nix { inherit sourceDate shortRev; };
    dated = mk "20260908010203" "abc1234";
    dirty = mk "20260908010203" null;
    noDate = mk null "abc1234";
    check = package: dist: display: ''
      test "$(${package}/bin/bdongle --version)" = "bdongle ${display}"
      PYTHONPATH=${package}/${pkgs.python313.sitePackages} ${pkgs.python313}/bin/python -c \
        'from importlib.metadata import version; from brain_dongle import __version__; assert version("brain-dongle") == "${dist}"; assert __version__ == "${display}"'
    '';
  in pkgs.runCommand "version-stamps" { } ''
    cd $TMPDIR
    ${check dated "2026.9.8" "2026.9.8 (abc1234)"}
    ${check dirty "0.0.0.dev0" "0.0.0.dev0"}
    ${check noDate "0.0.0.dev0" "0.0.0.dev0"}
    touch $out
  '';

  # A broken package build fails flake check.
  package = self.packages.${system}.bdongle;

  nixos-ingest = verify "nixos-ingest" [
    (t "timer OnCalendar" (c.systemd.timers.bdongle-ingest.timerConfig.OnCalendar == "*-*-* 03:30:00"))
    (t "timer Persistent" (c.systemd.timers.bdongle-ingest.timerConfig.Persistent == true))
    (t "service user" (svc.serviceConfig.User == "testuser"))
    (t "oneshot" (svc.serviceConfig.Type == "oneshot"))
    (t "migrate, ingest, then episodes build" (
      lib.length execStarts == 3
      && has "bdongle db migrate" (lib.elemAt execStarts 0)
      && has "bdongle ingest" (lib.elemAt execStarts 1)
      && has "bdongle episodes build" (lib.elemAt execStarts 2)))
    (t "alert unit runs bdongle alert" (has "bdongle alert" (toString alertSvc.serviceConfig.ExecStart)))
    (t "alert unit user" (alertSvc.serviceConfig.User == "testuser"))
    (t "alert unit oneshot" (alertSvc.serviceConfig.Type == "oneshot"))
    (t "alert unit has no timer" (!(c.systemd.timers ? "bdongle-alert@")))
    (t "ingest OnSuccess alert and private practice" (
      lib.splitString " " (toString svc.unitConfig.OnSuccess) == [ "bdongle-alert@success.service" "bdongle-practice-collect.service" ]))
    (t "practice on by default and independent of ingest" (
      c.services.bdongle-ingest.practiceCollect
      && !(lib.elem "bdongle-practice-collect.service" (ingestOrdering ++ svc.wants))
      && practice.serviceConfig.Type == "oneshot"
      && practice.serviceConfig.User == "testuser"
      && practice.serviceConfig.PrivateNetwork
      && !(practice.serviceConfig ? LoadCredential)
      && lib.hasSuffix "bdongle lab collect --summary" (toString practice.serviceConfig.ExecStart)
      && !(practice.unitConfig ? OnFailure)
      && !(c.systemd.timers ? bdongle-practice-collect)))
    (t "practice opt-out keeps alert" (
      !(noPractice.systemd.services ? bdongle-practice-collect)
      && lib.toList noPractice.systemd.services.bdongle-ingest.unitConfig.OnSuccess == [ "bdongle-alert@success.service" ]))
    (t "ingest OnFailure alert" (lib.toList svc.unitConfig.OnFailure == [ "bdongle-alert@failure.service" ]))
    (t "alert unit after postgres and network" (
      lib.all (u: lib.elem u alertSvc.after) [ "postgresql.service" "network-online.target" ]))
    (t "alert unit wants postgres and network" (
      lib.all (u: lib.elem u alertSvc.wants) [ "postgresql.service" "network-online.target" ]))
    (t "ingest has no ExecStopPost" (!(svc.serviceConfig ? ExecStopPost)))
    (t "alert unit LoadCredential" (
      lib.toList alertSvc.serviceConfig.LoadCredential == [ "secrets:/etc/bdongle/synthetic-secrets.toml" ]))
    (t "ingest has no LoadCredential" (!(svc.serviceConfig ? LoadCredential)))
    (t "snake_case key" (has "max_silent_nights = 3" configText))
    (t "no camelCase key" (!has "maxSilentNights" configText))
    (t "skip patterns rendered" (has "skip = [\"* * * * sat,sun\"]" configText))
    (t "skip omitted when empty" (lib.length (lib.splitString "skip = " configText) == 2))
    (t "hosts tables" (has "[hosts.alpha]" configText && has "[hosts.beta]" configText))
    (t "secrets credential key present" (has "secrets_credential = \"secrets\"" configText))
    (t "slack channel key present" (has "slack_channel = \"CFAKE00001\"" configText))
    (t "secrets file path never in config" (!has "synthetic-secrets" configText))
    (t "secrets and channel keys omitted when null" (
      !has "secrets_credential" configTextNull && !has "slack_channel" configTextNull))
    (t "channel and secrets keys sit before the host tables" (
      lib.hasInfix "slack_channel" (lib.head (lib.splitString "[hosts." configText))
      && lib.hasInfix "secrets_credential" (lib.head (lib.splitString "[hosts." configText))))
    (t "no slack_webhook text in config" (!has "slack_webhook" configText && !has "slack_webhook" configTextNull))
    (t "bad slackChannel fails at eval" (!(builtins.tryEval (builtins.deepSeq badChannelText badChannelText)).success))
    (t "pull and ingest never get LoadCredential" (
      !(svc.serviceConfig ? LoadCredential) && !(pullSvc.serviceConfig ? LoadCredential)))
    (t "LoadCredential absent when null" (!(cNull.systemd.services."bdongle-alert@".serviceConfig ? LoadCredential)))
    (t "slack unit user" (slackSvc.serviceConfig.User == "testuser"))
    (t "slack unit simple" (slackSvc.serviceConfig.Type == "simple"))
    (t "slack unit ExecStart" (has "bdongle slack serve" (toString slackSvc.serviceConfig.ExecStart)))
    (t "slack unit Restart" (slackSvc.serviceConfig.Restart == "always" && slackSvc.serviceConfig.RestartSec == 30))
    (t "slack unit LoadCredential" (
      lib.toList slackSvc.serviceConfig.LoadCredential == [ "secrets:/etc/bdongle/synthetic-secrets.toml" ]))
    (t "slack unit wantedBy multi-user" (lib.elem "multi-user.target" slackSvc.wantedBy))
    (t "slack unit after and wants postgres and network" (
      lib.all (u: lib.elem u slackSvc.after && lib.elem u slackSvc.wants) [ "postgresql.service" "network-online.target" ]))
    (t "no slack unit without allowed users" (!(cNoUsers.systemd.services ? bdongle-slack)))
    (t "no slack unit without secrets or channel" (!(cNull.systemd.services ? bdongle-slack)))
    (t "slack_allowed_users rendered" (has "slack_allowed_users = [\"UFAKEUSER1\"]" configText))
    (t "slack_allowed_users omitted when empty" (!has "slack_allowed_users" cNoUsers.environment.etc."bdongle/config.toml".text))
    (t "bad slackAllowedUsers fails at eval" (!(builtins.tryEval (builtins.deepSeq badUserText badUserText)).success))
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
    (t "ssh pull rendered under its host" (has "[hosts.cortex]\nmax_silent_nights = 1\nskip = [\"* * * * sat,sun\"]\npull = \"ssh://cortex\"\n" configText))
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
    (t "decision keys rendered before host tables" (
      has "decision_url = \"http://decision.invalid:8082/\"" decisionTop
      && has "decision_model = \"synthetic-model\"" decisionTop && failing decision == [ ]))
    (t "tailnet peer config and service tools" (
      has "approval_tailscale_peer = \"synthetic-peer-a\"" tailnetApproval.environment.etc."bdongle/config.toml".text
      && lib.elem pkgs.tailscale tailnetApproval.systemd.services.bdongle-serve.path
      && lib.elem pkgs.iproute2 tailnetApproval.systemd.services.bdongle-serve.path))
    (t "tailnet peer optional" (!has "approval_tailscale_peer" configText))
    (t "approvals off by default" (!has "approvals_enabled" configText))
    (t "live approvals and tunnel off by default" (
      !has "approvals_live_enabled" configText && !has "approvals_live_enabled" clickEvidenceText
      && !has "approval_dgx_tunnel" configText && !has "approval_dgx_tunnel" clickEvidenceText))
    (t "live approvals require an authenticated DGX forward" (
      lib.any (a: has "approvalsLive" a.message) (failing (decisionConfig { approvalsLive = true; }))))
    (t "insecure approval transport defaults off" (
      !((builtins.fromTOML configText).allow_insecure_approval_transport or false)))
    (t "insecure approval opt-in renders" (
      (builtins.fromTOML liveLan.environment.etc."bdongle/config.toml".text).allow_insecure_approval_transport))
    (t "live accepts explicit HTTP, verified TLS and selected peer" (
      !(lib.any (a: has "approvalsLive" a.message) (failing liveLan))
      && !(lib.any (a: has "approvalsLive" a.message) (failing liveTls))
      && !(lib.any (a: has "approvalsLive" a.message) (failing livePeer))))
    (t "approvals enabled without credential material in public config" (
      has "approvals_enabled = true" approvalsText
      && !has "approval_token" approvalsText && !has "serve_token" approvalsText))
    (t "click evidence off for ordinary observation" (
      !has "approval_click_evidence" configText && !has "approval_click_evidence" approvalsText))
    (t "click evidence uses the existing service" (
      has "approval_click_evidence = true" clickEvidenceText
      && !has "approval_token" clickEvidenceText && !has "serve_token" clickEvidenceText
      && !lib.any (name: has "telemetry" name) (builtins.attrNames clickEvidence.systemd.services)))
    (t "readiness and personalized scoring are opt-in" (
      !has "train_doctor" configText && !has "code_ryan_" configText
      && !(c.systemd.services ? bdongle-train-doctor)))
    (t "readiness renders only non-secret operator settings" (
      readinessText.code_ryan_url == "http://127.0.0.1:8124"
      && readinessText.code_ryan_model == "synthetic-code-ryan-v2"
      && readinessText.train_doctor == {
        ssh_host = "synthetic-spark";
        work_dir = "/scratch/synthetic";
        bf16_dir = "/checkpoints/synthetic";
        bf16_fingerprint = lib.concatStrings (lib.replicate 64 "a");
        decision_port = 8123;
        nvfp4_model = "synthetic-nvfp4-v1";
        training_tool = "synthetic-trainer";
        converter = "synthetic-converter";
        recovery_unit = "synthetic-inkling.service";
        min_shared_memory_bytes = 50000000000;
        min_free_disk_bytes = 100000000000;
      }
      && !(readiness.systemd.services ? bdongle-train-doctor) && failing readiness == [ ]))
    (t "decision screening opts in before host tables" (
      has "decision_screen = true" screeningTop && failing screening == [ ]))
    (t "decision screening omitted by default" (!has "decision_screen" decisionTop))
    (t "decision screening needs System One configuration" (
      lib.any (a: has "decisionScreen" a.message) (failing (decisionConfig { decisionScreen = true; }))))
    (t "decision keys omitted when unset" (!has "decision_url" configText && !has "decision_model" configText))
    (t "decision config rejects partial or malformed values" (
      let invalid = attrs:
        let cfg = decisionConfig attrs;
        in !(builtins.tryEval (builtins.deepSeq (failing cfg) (failing cfg))).success
          || lib.any (a: has "decision" a.message) (failing cfg);
      in invalid { decisionUrl = "http://decision.invalid"; }
        && invalid { decisionModel = "synthetic-model"; }
        && invalid { decisionUrl = "ftp://decision.invalid"; decisionModel = "synthetic-model"; }
        && invalid { decisionUrl = "http://decision.invalid"; decisionModel = " "; }))
    (t "embed keys rendered when set" (
      has "embed_url = \"http://embed.invalid:8082/v1/\"" embedText && has "embed_model = \"synthetic-embed\"" embedText))
    (t "embed keys absent when null" (!has "embed_url" configText && !has "embed_model" configText))
    (t "embed keys sit before the host tables" (
      let top = lib.head (lib.splitString "[hosts." embedText); in
      has "embed_url" top && has "embed_model" top))
    (t "embed service ExecStart is bdongle embed" (lib.hasSuffix "bdongle embed" (toString embedSvc.serviceConfig.ExecStart)))
    (t "embed service oneshot as user" (embedSvc.serviceConfig.Type == "oneshot" && embedSvc.serviceConfig.User == "testuser"))
    (t "embed service after postgres, network and ingest" (
      lib.all (u: lib.elem u embedSvc.after) [ "postgresql.service" "network-online.target" "bdongle-ingest.service" ]))
    (t "embed service wants postgres and network" (
      lib.all (u: lib.elem u embedSvc.wants) [ "postgresql.service" "network-online.target" ]))
    (t "embed service has no LoadCredential" (!(embedSvc.serviceConfig ? LoadCredential)))
    (t "embed timer OnCalendar default 04:00" (embedTimer.OnCalendar == "*-*-* 04:00:00"))
    (t "embed timer follows embedTime" (
      nixosEmbedTime.config.systemd.timers.bdongle-embed.timerConfig.OnCalendar == "*-*-* 05:30:00"))
    (t "embed timer Persistent" (embedTimer.Persistent == true))
    (t "embed timer wantedBy timers.target" (lib.elem "timers.target" cEmbed.systemd.timers.bdongle-embed.wantedBy))
    (t "no embed service or timer without embed options" (
      !(c.systemd.services ? bdongle-embed) && !(c.systemd.timers ? bdongle-embed)))
    (t "bad embedUrl fails at eval" (!(builtins.tryEval (builtins.deepSeq badEmbedText badEmbedText)).success))
    (t "embedUrl without embedModel fails an assertion" (
      lib.length (lib.filter (a: !a.assertion) nixosHalfEmbed.config.assertions) == 1
      && lib.length (failingEmbedPairing nixosHalfEmbed.config) == 1))
    (t "embedModel without embedUrl fails an assertion" (
      lib.length (lib.filter (a: !a.assertion) nixosModelOnly.config.assertions) == 1
      && lib.length (failingEmbedPairing nixosModelOnly.config) == 1))
    (t "embedTime accepts HH:MM and rejects bad values" (
      embedTimeOk "05:30" && !embedTimeOk "25:00" && !embedTimeOk "4:00" && !embedTimeOk ""))
    (t "embed pairing assertion holds when neither or both set" (
      failingEmbedPairing cEmbed == [ ] && failingEmbedPairing c == [ ]))
    (t "dream ExecStart ends with dream --until 07:00" (lib.hasSuffix "bdongle dream --until 07:00" (toString dreamSvc.serviceConfig.ExecStart)))
    (t "dream service oneshot as user" (dreamSvc.serviceConfig.Type == "oneshot" && dreamSvc.serviceConfig.User == "testuser"))
    (t "dream does not migrate" (!has "db migrate" (toString dreamSvc.serviceConfig.ExecStart)))
    (t "dream after postgres, network and embed" (
      lib.all (u: lib.elem u dreamSvc.after) [ "postgresql.service" "network-online.target" "bdongle-embed.service" ]))
    (t "dream wants postgres and network" (
      lib.all (u: lib.elem u dreamSvc.wants) [ "postgresql.service" "network-online.target" ]))
    (t "dream OnSuccess and OnFailure start recap" (
      lib.toList dreamSvc.unitConfig.OnSuccess == [ "bdongle-recap.service" ]
      && lib.toList dreamSvc.unitConfig.OnFailure == [ "bdongle-recap.service" ]))
    (t "dream timer OnCalendar 04:30" (dreamTimer.timerConfig.OnCalendar == "*-*-* 04:30:00"))
    (t "decision nightly uses the same dream timer and opts in before host tables" (
      has "decision_nightly = true" nightlyTop && failing nightly == [ ]
      && nightly.systemd.timers.bdongle-dream.timerConfig.OnCalendar == dreamTimer.timerConfig.OnCalendar
      && nightly.systemd.services.bdongle-dream.serviceConfig.ExecStart == dreamSvc.serviceConfig.ExecStart))
    (t "decision nightly off by default" (
      !cDream.services.bdongle-ingest.decisionNightly && !has "decision_nightly" dreamText))
    (t "dream timer Persistent false" (dreamTimer.timerConfig.Persistent == false))
    (t "dream timer wantedBy timers.target" (lib.elem "timers.target" dreamTimer.wantedBy))
    (t "recap ExecStart is bdongle recap" (lib.hasSuffix "bdongle recap" (toString recapSvc.serviceConfig.ExecStart)))
    (t "recap oneshot as user" (recapSvc.serviceConfig.Type == "oneshot" && recapSvc.serviceConfig.User == "testuser"))
    (t "recap after and wants postgres and network" (
      lib.all (u: lib.elem u recapSvc.after && lib.elem u recapSvc.wants) [ "postgresql.service" "network-online.target" ]))
    (t "recap LoadCredential names the secrets" (
      lib.toList recapSvc.serviceConfig.LoadCredential == [ "secrets:/etc/bdongle/synthetic-secrets.toml" ]))
    (t "recap has no timer" (!(cDream.systemd.timers ? bdongle-recap)))
    (t "llm keys rendered" (
      has "llm_url = \"http://llm.invalid:8081/v1/\"" dreamText && has "llm_model = \"synthetic-llm\"" dreamText))
    (t "llm keys sit before the host tables" (
      let top = lib.head (lib.splitString "[hosts." dreamText); in
      has "llm_url" top && has "llm_model" top))
    (t "llm keys absent when null" (!has "llm_url" embedText && !has "llm_model" embedText))
    (t "judge line rendered before the host tables" (
      let top = lib.head (lib.splitString "[hosts." judgeText); in has "judge = true" top))
    (t "judge key absent by default" (!has "judge" dreamText))
    (t "judge without llm fails exactly one assertion naming judge" (
      lib.length (failingJudge nixosJudgeNoLlm.config) == 1))
    (t "judge assertion holds with llm set or judge off" (
      failingJudge nixosJudge.config == [ ] && failingJudge cDream == [ ]))
    (t "dreamTime and dreamUntil render" (
      nixosDreamTimes.config.systemd.timers.bdongle-dream.timerConfig.OnCalendar == "*-*-* 05:00:00"
      && lib.hasSuffix "bdongle dream --until 06:30" (toString nixosDreamTimes.config.systemd.services.bdongle-dream.serviceConfig.ExecStart)))
    (t "bad dreamTime fails at eval" (dreamOk "dreamTime" "05:00" && !dreamOk "dreamTime" "25:00" && !dreamOk "dreamTime" "4:30"))
    (t "bad dreamUntil fails at eval" (dreamOk "dreamUntil" "06:30" && !dreamOk "dreamUntil" "7am"))
    (t "llmUrl alone fails the pairing assertion" (lib.length (failingLlmPairing nixosLlmUrlOnly.config) == 1))
    (t "llmModel alone fails the pairing assertion" (lib.length (failingLlmPairing nixosLlmModelOnly.config) == 1))
    (t "llm without embedder fails the needs-embedder assertion" (
      lib.length (failingLlmNeedsEmbed nixosLlmNoEmbed.config) == 1))
    (t "llm assertions hold when set properly or unset" (
      failingLlmPairing cDream == [ ] && failingLlmNeedsEmbed cDream == [ ]
      && failingLlmPairing cEmbed == [ ] && failingLlmNeedsEmbed cEmbed == [ ]))
    (t "no dream unit or timer without llm" (
      !(cEmbed.systemd.services ? bdongle-dream) && !(cEmbed.systemd.timers ? bdongle-dream)
      && !(cEmbed.systemd.services ? bdongle-recap)))
    (t "no dream unit or timer with llm but no embedder" (
      !(nixosLlmNoEmbed.config.systemd.services ? bdongle-dream)
      && !(nixosLlmNoEmbed.config.systemd.timers ? bdongle-dream)
      && !(nixosLlmNoEmbed.config.systemd.services ? bdongle-recap)))
    (t "other units unchanged without llm" (sameUnits cEmbed cDream))
    (t "no recap unit and no OnSuccess without secrets or channel" (
      !(nixosDreamNull.config.systemd.services ? bdongle-recap)
      && nixosDreamNull.config.systemd.services ? bdongle-dream
      && !(nixosDreamNull.config.systemd.services.bdongle-dream.unitConfig ? OnSuccess)
      && !(nixosDreamNull.config.systemd.services.bdongle-dream.unitConfig ? OnFailure)))
    (t "serve unit ExecStart is bdongle serve" (lib.hasSuffix "bdongle serve" (toString serveSvc.serviceConfig.ExecStart)))
    (t "serve unit simple as user" (serveSvc.serviceConfig.Type == "simple" && serveSvc.serviceConfig.User == "testuser"))
    (t "serve unit Restart" (serveSvc.serviceConfig.Restart == "always" && serveSvc.serviceConfig.RestartSec == 10))
    (t "serve unit LoadCredential" (
      lib.toList serveSvc.serviceConfig.LoadCredential == [ "secrets:/etc/bdongle/synthetic-secrets.toml" ]))
    (t "decision settings restart the receiver without embedding secrets" (
      serveSvc.restartTriggers != changedServe.systemd.services.bdongle-serve.restartTriggers
      && !(has "synthetic-secrets.toml" changedServe.environment.etc."bdongle/config.toml".text)
      && lib.toList changedServe.systemd.services.bdongle-serve.serviceConfig.LoadCredential
        == [ "secrets:/etc/bdongle/synthetic-secrets.toml" ]))
    (t "serve unit wantedBy multi-user" (lib.elem "multi-user.target" serveSvc.wantedBy))
    (t "serve unit after and wants postgres and network" (
      lib.all (u: lib.elem u serveSvc.after && lib.elem u serveSvc.wants) [ "postgresql.service" "network-online.target" ]))
    (t "serve port open on tailscale0" (cServe.networking.firewall.interfaces.tailscale0.allowedTCPPorts == [ 8765 ]))
    (t "serve port not on the global firewall list" (!lib.elem 8765 cServe.networking.firewall.allowedTCPPorts))
    (t "tailscale0 is the only interface opening the serve port" (
      lib.attrNames (lib.filterAttrs (_: i: lib.elem 8765 i.allowedTCPPorts) cServe.networking.firewall.interfaces) == [ "tailscale0" ]))
    (t "serve keys rendered before the host tables" (
      has "serve_host = \"0.0.0.0\"" serveTop && has "serve_port = 8765" serveTop))
    (t "no serve unit or serve_ line by default" (
      !(c.systemd.services ? bdongle-serve) && !has "serve_" configText
      && !lib.elem 8765 c.networking.firewall.allowedTCPPorts
      && !(c.networking.firewall.interfaces ? tailscale0 && lib.elem 8765 c.networking.firewall.interfaces.tailscale0.allowedTCPPorts)))
    (t "serve without secretsFile fails exactly one assertion naming serve_token" (
      lib.length (failing nixosServeNull.config) == 1 && lib.length (failingServeToken nixosServeNull.config) == 1))
    (t "serve assertion holds with a secretsFile" (failingServeToken cServe == [ ] && failing cServe == [ ]))
  ];
}
