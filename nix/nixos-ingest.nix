# NixOS module on brain-dongle: hourly `bdongle pull --all` (01:00-06:00) from the hosts that set `pull`,
# then nightly `db migrate`, `ingest`, `episodes build` and `alert`, and (with an embedder configured)
# `embed` an hour later, then (with an LLM too) `dream` at 04:30 until 07:00 and a Slack `recap`.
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
    '' + lib.optionalString (h.skip != [ ]) ''
      skip = ${q h.skip}
    '' + lib.optionalString (h.pull != null) ''
      pull = ${q h.pull}
    '')
    cfg.hosts);
  pulling = lib.any (h: h.pull != null) (lib.attrValues cfg.hosts);
  pullUnit = "bdongle-pull.service";
  embedding = cfg.embedUrl != null && cfg.embedModel != null;
  dreaming = embedding && cfg.llmUrl != null && cfg.llmModel != null;
  recapping = dreaming && cfg.secretsFile != null && cfg.slackChannel != null;
  hhmm = lib.types.strMatching "([01][0-9]|2[0-3]):[0-5][0-9]";
  pullTarget = lib.types.addCheck lib.types.str
    (v: v == "local" || lib.hasPrefix "ssh://" v) // {
      description = ''"local" or a string starting with "ssh://"'';
    };
  decisionOrigin = lib.types.addCheck lib.types.str (url:
    let matches = builtins.match "https?://([A-Za-z0-9._-]+|[[][0-9A-Fa-f:.]+[]])(:([0-9]+))?/?" url;
        port = if matches == null then null else builtins.elemAt matches 2;
    in matches != null && (port == null || (builtins.stringLength port <= 5
      && lib.toInt port > 0 && lib.toInt port <= 65535)));
  configText = ''
    inbox = ${q cfg.inbox}
    archive = ${q cfg.archive}
  ''
  + lib.optionalString (cfg.secretsFile != null) ''
    secrets_credential = "secrets"
  ''
  + lib.optionalString (cfg.slackChannel != null) ''
    slack_channel = ${q cfg.slackChannel}
  ''
  + lib.optionalString (cfg.slackAllowedUsers != [ ]) ''
    slack_allowed_users = ${q cfg.slackAllowedUsers}
  ''
  + lib.optionalString cfg.serve ''
    serve_host = ${q cfg.serveHost}
    serve_port = ${toString cfg.servePort}
  ''
  + lib.optionalString (cfg.embedUrl != null) ''
    embed_url = ${q cfg.embedUrl}
  ''
  + lib.optionalString (cfg.embedModel != null) ''
    embed_model = ${q cfg.embedModel}
  ''
  + lib.optionalString (cfg.llmUrl != null) ''
    llm_url = ${q cfg.llmUrl}
  ''
  + lib.optionalString (cfg.llmModel != null) ''
    llm_model = ${q cfg.llmModel}
  ''
  + lib.optionalString (cfg.decisionUrl != null && cfg.decisionModel != null) ''
    decision_url = ${q cfg.decisionUrl}
    decision_model = ${q cfg.decisionModel}
  ''
  + lib.optionalString (cfg.codeRyanUrl != null && cfg.codeRyanModel != null) ''
    code_ryan_url = ${q cfg.codeRyanUrl}
    code_ryan_model = ${q cfg.codeRyanModel}
  ''
  + lib.optionalString cfg.approvals ''
    approvals_enabled = true
  ''
  + lib.optionalString (cfg.approvals && cfg.approvalClickEvidence) ''
    approval_click_evidence = true
  ''
  + lib.optionalString cfg.approvalsLive ''
    approvals_live_enabled = true
  ''
  + lib.optionalString (cfg.approvalTailscalePeer != null) ''
    approval_tailscale_peer = ${q cfg.approvalTailscalePeer}
  ''
  + lib.optionalString cfg.allowInsecureApprovalTransport ''
    allow_insecure_approval_transport = true
  ''
  + lib.optionalString cfg.approvalDgxTunnel ''
    approval_dgx_tunnel = true
  ''
  + lib.optionalString cfg.decisionScreen ''
    decision_screen = true
  ''
  + lib.optionalString cfg.decisionNightly ''
    decision_nightly = true
  ''
  + lib.optionalString cfg.judge ''
    judge = true
  ''
  + hostTables
  + lib.optionalString (cfg.trainDoctor != null) (let doctor = cfg.trainDoctor; in ''
    [train_doctor]
    ssh_host = ${q doctor.sshHost}
    work_dir = ${q doctor.workDir}
    bf16_dir = ${q doctor.bf16Dir}
    bf16_fingerprint = ${q doctor.bf16Fingerprint}
    decision_port = ${toString doctor.decisionPort}
    nvfp4_model = ${q doctor.nvfp4Model}
    training_tool = ${q doctor.trainingTool}
    converter = ${q doctor.converter}
    recovery_unit = ${q doctor.recoveryUnit}
    min_shared_memory_bytes = ${toString doctor.minSharedMemoryBytes}
    min_free_disk_bytes = ${toString doctor.minFreeDiskBytes}
  '' + lib.optionalString (doctor.workloadPorts != [ ]) ''
    workload_ports = ${q doctor.workloadPorts}
  '');
in
{
  options.services.bdongle-ingest = {
    enable = lib.mkEnableOption "the nightly bdongle ingest job";
    practiceCollect = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        After successful ingest and episode build, save private practice cases in local PostgreSQL.
        This includes earlier archived calls on upgrade. Set false before upgrading to opt out.
      '';
    };
    user = lib.mkOption {
      type = lib.types.str;
      default = "ryan";
      description = "User the job runs as; owns the inbox and archive.";
    };
    time = lib.mkOption {
      type = hhmm;
      default = "03:00";
      description = "Local time of day (HH:MM) to run.";
    };
    embedUrl = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching "https?://.+");
      default = null;
      example = "http://spark.invalid:8082/v1/";
      description = "Base URL of the embedding server. Set together with embedModel; null turns embedding off.";
    };
    embedModel = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching ".+");
      default = null;
      description = "Model name sent to the embedding server. Set together with embedUrl.";
    };
    embedTime = lib.mkOption {
      type = hhmm;
      default = "04:00";
      description = "Local time of day (HH:MM) to run `bdongle embed`, after the nightly ingest.";
    };
    llmUrl = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching "https?://.+");
      default = null;
      example = "http://spark.invalid:8081/v1/";
      description = "Base URL of the LLM server `bdongle dream` uses. Set together with llmModel, and needs the embedder; null turns dreaming off.";
    };
    llmModel = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching ".+");
      default = null;
      description = "Model name sent to the LLM server. Set together with llmUrl.";
    };
    approvals = lib.mkEnableOption "approval observations from separately enrolled personal hosts";
    approvalClickEvidence = lib.mkEnableOption "accept filtered Codex click evidence on the existing observation service";
    approvalsLive = lib.mkEnableOption "live approval gate on individually enabled projects with verified Codex paths";
    approvalTailscalePeer = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching "[A-Za-z0-9_-]+");
      default = null;
      description = "Stable Tailscale peer ID for approval model requests.";
    };
    allowInsecureApprovalTransport = lib.mkEnableOption "insecure HTTP for approval model requests";
    approvalDgxTunnel = lib.mkEnableOption "operator attestation that decisionUrl is an authenticated DGX forward on numeric loopback";
    codeRyanUrl = lib.mkOption {
      type = lib.types.nullOr decisionOrigin;
      default = null;
      description = "Optional base URL of the local Code-Ryan System One endpoint for offline comparison.";
    };
    codeRyanModel = lib.mkOption {
      type = lib.types.nullOr (lib.types.addCheck lib.types.str (name: builtins.match ".*[^[:space:]].*" name != null));
      default = null;
      description = "Revision-pinned model ID of the Code-Ryan candidate. Set together with codeRyanUrl.";
    };
    trainDoctor = lib.mkOption {
      type = lib.types.nullOr (lib.types.submodule {
        options = let
          string = description: lib.mkOption { inherit description; type = lib.types.str; };
          positive = description: lib.mkOption { inherit description; type = lib.types.ints.positive; };
        in {
          sshHost = string "Verified SSH host or alias for the Spark.";
          workDir = string "Absolute remote working directory whose free disk space to check.";
          bf16Dir = string "Absolute remote BF16 safetensors directory.";
          bf16Fingerprint = string "Expected SHA-256 of the BF16 config and shard headers.";
          decisionPort = lib.mkOption {
            type = lib.types.port;
            description = "Loopback port of the Spark Decision service.";
          };
          nvfp4Model = string "Expected NVFP4 model ID exposed by the Decision service.";
          trainingTool = string "Training executable to look up in the Spark SSH session PATH.";
          converter = string "NVFP4 conversion executable to look up in the Spark SSH session PATH.";
          recoveryUnit = string "Systemd unit that a supervised trial would need to restore.";
          minSharedMemoryBytes = positive "Operator-set minimum available shared memory in bytes.";
          minFreeDiskBytes = positive "Operator-set minimum free working disk in bytes.";
          workloadPorts = lib.mkOption {
            type = lib.types.listOf lib.types.port;
            default = [ ];
            description = "Up to four additional loopback ports to check for vLLM requests.";
          };
        };
      });
      default = null;
      description = "Settings for the on-demand, read-only Spark readiness probe.";
    };
    decisionUrl = lib.mkOption {
      type = lib.types.nullOr decisionOrigin;
      default = null;
      example = "http://spark.invalid:8083";
      description = "Base HTTP(S) URL of the System One server. Set together with decisionModel.";
    };
    decisionModel = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching ".*[^[:space:]].*");
      default = null;
      description = "Model name sent to System One. Set together with decisionUrl.";
    };
    decisionScreen = lib.mkEnableOption "System One screening in bdongle dream. Score a policy and run bdongle decisions screen enable to start skipping confident none answers";
    decisionNightly = lib.mkEnableOption "nightly decision extraction, opportunities and approval audits in bdongle dream";
    judge = lib.mkEnableOption "the evidence judge: the dream and `bdongle lessons requalify` judge a lesson's evidence before it goes live. Turn it on only after reading `bdongle judge score`; needs llmUrl and llmModel";
    dreamTime = lib.mkOption {
      type = hhmm;
      default = "04:30";
      description = "Local time of day (HH:MM) to start `bdongle dream`, after the nightly embed.";
    };
    dreamUntil = lib.mkOption {
      type = hhmm;
      default = "07:00";
      description = "Local time of day (HH:MM) the dream stops, so it yields the Spark to Ryan.";
    };
    serve = lib.mkEnableOption "the bdongle-serve daemon (`bdongle serve`), which needs secretsFile with serve_token";
    servePort = lib.mkOption {
      type = lib.types.port;
      default = 8765;
      description = "TCP port `bdongle serve` listens on.";
    };
    serveHost = lib.mkOption {
      type = lib.types.str;
      default = "0.0.0.0";
      description = "Address `bdongle serve` binds to.";
    };
    serveInterface = lib.mkOption {
      type = lib.types.str;
      default = "tailscale0";
      description = "The only interface whose firewall opens servePort.";
    };
    hosts = lib.mkOption {
      type = lib.types.attrsOf (lib.types.submodule {
        options.maxSilentNights = lib.mkOption {
          type = lib.types.ints.unsigned;
          default = 1;
          description = "Nights without a heartbeat before alerting.";
        };
        options.skip = lib.mkOption {
          type = lib.types.listOf (lib.types.strMatching "[^ ]+( +[^ ]+){4}");
          default = [ ];
          example = [ "* * * * sat,sun" ];
          description = ''
            Five-field cron patterns (minute hour day month weekday, local time). While one matches,
            `bdongle pull` skips the host (unless --force), and the nightly alert does not count that
            time toward maxSilentNights. The 01:00-06:00 pulls of Friday night fall on Saturday.
          '';
        };
        options.pull = lib.mkOption {
          type = lib.types.nullOr pullTarget;
          default = null;
          example = "ssh://cortex";
          description = ''
            Where `bdongle pull` fetches this host from: "local" or "ssh://<host>" (ssh as the
            job's user, with that user's own ssh setup). Null means the host is not pulled.
          '';
        };
      });
      default = { };
      description = "Hosts expected to report, by name. Those with `pull` set are pulled hourly.";
    };
    pullTimes = lib.mkOption {
      type = lib.types.strMatching "[0-9][0-9](\\.\\.[0-9][0-9])?:[0-5][0-9]";
      default = "01..06:00";
      description = "Time part of a systemd OnCalendar for `bdongle pull --all`, after `*-*-*` (e.g. `01..06:00`).";
    };
    secretsFile = lib.mkOption {
      type = lib.types.nullOr lib.types.str;
      default = null;
      description = ''
        Path to the root-owned 0600 TOML secrets file (Slack tokens, serve_token). systemd reads it as root and
        passes it to the alert unit, the recap unit, the bdongle-slack unit and the bdongle-serve unit only, with LoadCredential. Never read at eval time. While the alert
        unit runs (a few seconds nightly), and for as long as bdongle-slack or bdongle-serve runs, other processes of
        the same user may be able to read its credentials directory.
      '';
    };
    slackChannel = lib.mkOption {
      type = lib.types.nullOr (lib.types.strMatching "[CG][A-Z0-9]{8,}");
      default = null;
      example = "C0123456789";
      description = "ID of the Slack channel the alert posts to.";
    };
    slackAllowedUsers = lib.mkOption {
      type = lib.types.listOf (lib.types.strMatching "[UW][A-Z0-9]{8,}");
      default = [ ];
      example = [ "U0123456789" ];
      description = ''
        Slack user IDs `bdongle slack serve` answers. The bdongle-slack unit exists only when this,
        secretsFile and slackChannel are all set.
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
      description = "Where `bdongle pull` writes.";
    };
    archive = lib.mkOption {
      type = lib.types.str;
      default = "/var/lib/braindongle/archive";
      description = "Where ingest keeps raw files.";
    };
  };

  config = lib.mkIf cfg.enable (lib.mkMerge [
    {
    assertions = [
      {
        assertion = !cfg.approvalClickEvidence || cfg.approvals;
        message = "services.bdongle-ingest.approvalClickEvidence requires approvals.";
      }
      {
        assertion = !cfg.approvalsLive || (cfg.serve && cfg.approvals && cfg.approvalClickEvidence
          && cfg.decisionUrl != null
          && (if cfg.approvalTailscalePeer != null then lib.hasPrefix "http://" cfg.decisionUrl else
            ((cfg.approvalDgxTunnel
              && builtins.match "http://(127[.]([0-9]{1,3}[.]){2}[0-9]{1,3}|[[]::1[]])(:[0-9]+)?/?" cfg.decisionUrl != null)
            || (cfg.allowInsecureApprovalTransport && lib.hasPrefix "http://" cfg.decisionUrl
              && builtins.match "http://(127[.]([0-9]{1,3}[.]){2}[0-9]{1,3}|[[]::1[]])(:[0-9]+)?/?" cfg.decisionUrl == null)
            || lib.hasPrefix "https://" cfg.decisionUrl))
          && cfg.decisionUrl != null && cfg.decisionModel != null);
        message = "services.bdongle-ingest.approvalsLive requires serve, approvals, approvalClickEvidence, eligible transport and System One configuration.";
      }
      {
        assertion = (cfg.codeRyanUrl == null) == (cfg.codeRyanModel == null);
        message = "services.bdongle-ingest.codeRyanUrl and codeRyanModel must be set together.";
      }
      {
        assertion = (cfg.decisionUrl == null) == (cfg.decisionModel == null);
        message = "services.bdongle-ingest.decisionUrl and decisionModel must be set together.";
      }
      {
        assertion = (cfg.embedUrl == null) == (cfg.embedModel == null);
        message = "services.bdongle-ingest.embedUrl and embedModel must be set together (config load rejects one without the other).";
      }
      {
        assertion = (cfg.llmUrl == null) == (cfg.llmModel == null);
        message = "services.bdongle-ingest.llmUrl and llmModel must be set together (config load rejects one without the other).";
      }
      {
        assertion = cfg.llmUrl == null || cfg.embedUrl != null;
        message = "services.bdongle-ingest.llmUrl needs embedUrl set: dreaming embeds lessons.";
      }
      {
        assertion = !cfg.decisionScreen || (cfg.decisionUrl != null && cfg.decisionModel != null);
        message = "services.bdongle-ingest.decisionScreen needs decisionUrl and decisionModel.";
      }
      {
        assertion = !cfg.decisionNightly || (dreaming && cfg.decisionUrl != null);
        message = "services.bdongle-ingest.decisionNightly needs the dream and decisionUrl and decisionModel.";
      }
      {
        assertion = !cfg.judge || (cfg.llmUrl != null && cfg.llmModel != null);
        message = "services.bdongle-ingest.judge needs llmUrl and llmModel set: the judge calls the LLM.";
      }
    ];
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
        ExecStart = [ "${exe} db migrate" "${exe} ingest" "${exe} episodes build" ];
      };
      # Alert runs whether or not ingest succeeded, so a failed night still alerts. It is its own
      # unit because ExecStopPost has no $CREDENTIALS_DIRECTORY.
      # A template: with both directives on one target, systemd 262 sets no MONITOR_* variables.
      onSuccess = [ "bdongle-alert@success.service" ]
        ++ lib.optional cfg.practiceCollect "bdongle-practice-collect.service";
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
      } // lib.optionalAttrs (cfg.secretsFile != null) {
        LoadCredential = "secrets:${cfg.secretsFile}";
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
    (lib.mkIf cfg.practiceCollect {
      systemd.services.bdongle-practice-collect = {
        description = "Refresh private practice cases from local records";
        after = [ "postgresql.service" "bdongle-ingest.service" ];
        serviceConfig = {
          Type = "oneshot";
          User = cfg.user;
          PrivateNetwork = true;
          ExecStart = "${exe} lab collect --summary";
        };
      };
    })
    (lib.mkIf dreaming {
      # Dreams run in the Ryan-free window only: no Persistent, so a boot never starts a daytime run.
      systemd.services.bdongle-dream = {
        description = "Dream: reflect on new braindongle episodes into lessons";
        after = [ "postgresql.service" "network-online.target" "bdongle-embed.service" ];
        wants = [ "postgresql.service" "network-online.target" ];
        serviceConfig = {
          Type = "oneshot";
          User = cfg.user;
          ExecStart = "${exe} dream --until ${cfg.dreamUntil}";
        };
      } // lib.optionalAttrs recapping {
        # A failed night still reports what changed.
        onSuccess = [ "bdongle-recap.service" ];
        onFailure = [ "bdongle-recap.service" ];
      };
      systemd.timers.bdongle-dream = {
        description = "Nightly bdongle dream";
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnCalendar = "*-*-* ${cfg.dreamTime}:00";
          Persistent = false;
        };
      };
    })
    (lib.mkIf recapping {
      # Not a template: recap needs no MONITOR_* variables.
      systemd.services.bdongle-recap = {
        description = "Post the braindongle dream recap to Slack";
        after = [ "postgresql.service" "network-online.target" ];
        wants = [ "postgresql.service" "network-online.target" ];
        serviceConfig = {
          Type = "oneshot";
          User = cfg.user;
          ExecStart = "${exe} recap";
          LoadCredential = "secrets:${cfg.secretsFile}";
        };
      };
    })
    (lib.mkIf (cfg.secretsFile != null && cfg.slackChannel != null && cfg.slackAllowedUsers != [ ]) {
      systemd.services.bdongle-slack = {
        description = "braindongle Slack bot (Socket Mode)";
        restartTriggers = [ config.environment.etc."bdongle/config.toml".source ];
        path = [ pkgs.openssh ];
        wantedBy = [ "multi-user.target" ];
        after = [ "postgresql.service" "network-online.target" ];
        wants = [ "postgresql.service" "network-online.target" ];
        serviceConfig = {
          Type = "simple";
          User = cfg.user;
          ExecStart = "${exe} slack serve";
          Restart = "always";
          RestartSec = 30;
          LoadCredential = "secrets:${cfg.secretsFile}";
        };
      };
    })
    {
      assertions = [{
        assertion = !cfg.serve || cfg.secretsFile != null;
        message = "services.bdongle-ingest.serve needs secretsFile set: bdongle serve reads serve_token from it.";
      }];
    }
    (lib.mkIf (cfg.serve && cfg.secretsFile != null) {
      systemd.services.bdongle-serve = {
        description = "braindongle serve daemon (/prime and MCP)";
        restartTriggers = [ config.environment.etc."bdongle/config.toml".source ];
        path = lib.optionals (cfg.approvalTailscalePeer != null) [ pkgs.tailscale pkgs.iproute2 ];
        wantedBy = [ "multi-user.target" ];
        after = [ "postgresql.service" "network-online.target" ];
        wants = [ "postgresql.service" "network-online.target" ];
        serviceConfig = {
          Type = "simple";
          User = cfg.user;
          ExecStart = "${exe} serve";
          Restart = "always";
          RestartSec = 10;
          LoadCredential = "secrets:${cfg.secretsFile}";
        };
      };
      networking.firewall.interfaces.${cfg.serveInterface}.allowedTCPPorts = [ cfg.servePort ];
    })
    (lib.mkIf embedding {
      # No LoadCredential: the embedder needs no secret.
      systemd.services.bdongle-embed = {
        description = "Embed new braindongle episodes on the Spark";
        after = [ "postgresql.service" "network-online.target" "bdongle-ingest.service" ];
        wants = [ "postgresql.service" "network-online.target" ];
        serviceConfig = {
          Type = "oneshot";
          User = cfg.user;
          ExecStart = "${exe} embed";
        };
      };
      systemd.timers.bdongle-embed = {
        description = "Nightly bdongle embed";
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnCalendar = "*-*-* ${cfg.embedTime}:00";
          Persistent = true;
        };
      };
    })
    (lib.mkIf pulling {
      # Runs as the user on purpose: the job uses that user's ~/.ssh, so no sandboxing hides it.
      systemd.services.bdongle-pull = {
        description = "Pull host snapshots into the braindongle inbox";
        after = [ "postgresql.service" "network-online.target" ];
        wants = [ "postgresql.service" "network-online.target" ];
        serviceConfig = {
          Type = "oneshot";
          User = cfg.user;
          ExecStart = [ "${exe} db migrate" "${exe} pull --all" ];
        };
      };
      systemd.timers.bdongle-pull = {
        description = "Hourly bdongle pull";
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnCalendar = "*-*-* ${cfg.pullTimes}:00";
          Persistent = true;
        };
      };
      # Starting ingest pulls in its own pull job and waits for it; a pull already running merges.
      systemd.services.bdongle-ingest = {
        after = [ pullUnit ];
        wants = [ pullUnit ];
      };
    })
    (lib.mkIf (cfg.resticBackup != null) {
      services.restic.backups.${cfg.resticBackup}.paths = [ cfg.archive ];
    })
  ]);
}
