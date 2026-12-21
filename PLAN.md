# Plan: Brief 3 — Drill lab

Monitoring with alerts that link to runbooks, and three fault drills that are scripted,
measured and repeatable. Evidence of every run is kept for Brief 5.

Status (2026-12-21): Phase 1 done (PR 3; bootstrap applied by the owner; first session:
node Ready and app running 1 min 41 s after launch; stop leaves no instance; the
project42 node is gone). Phase 2 done (PR 4). Audit fixes in PR 5. Phase 3 done (PR 6).
Phase 4 done (PR 7, operator deny rules for Claude in PR 8; bootstrap applied by the owner
2026-12-16). Phase 5 done (PR 9). Phase 6 done (PR 10; docs, ADR 0003 and the learning
log in PR 11). Node checkpoints of Phases 1–4 passed on 2026-12-16 (see "Checked on the
node" under Phase 4). Phase 7 runs done 2026-12-16 (all seven inside the maxima;
postmortems 0001–0003). Phase 7b done 2026-12-17: runbooks followed by hand for all three
drills, `bad-release` ×4 in total, all inside the maxima. The closing idle check passed on
2026-12-18, so the acceptance list below is complete. Open, outside the acceptance: the
pull-request path of `bad-release` (`broken.patch`, once by hand), a postmortem for the
`disk-full-visible` and `health-check-fail` drills, why a poll can take up to 77 s, and a
`.spec.suspend` check in the `app-high-error-rate` runbook (postmortem 0003).
Working folder: `C:\pokusy\project43`.

---

## 0. Starting point (checked 2026-12-15)

| | projekt41 (Brief 1) | project42 (Brief 2) |
|---|---|---|
| Repository | `pdobesh/projekt41`, public | `pdobesh/project42`, public, PRs 1–13 merged, no open PRs or issues |
| AWS | same account, `eu-north-1` (an SCP allows no other region); owns the GitHub OIDC provider | same account; `create_oidc_provider = false` |
| Node | `m7i-flex.large` (8 GiB), on/off by `node_enabled`; Phase 5 (session) not started | `t3.small` (**2 GiB**), AL2023, k3s v1.37.3, **running since 2026-12-15 14:30 UTC**, SSM agent online |
| GitOps | none | Flux v2.10.2, **source + kustomize controllers only** |
| App | none | `/health`, `/metrics`, `/work`, `/debug/alloc`; `DRILL_HOOKS=off` in git |
| CI | plan on PR, apply after approval (`prod`) | `app`, `gitops` (kind), `infra`, `verify-digest` (required check); apply in env `infra` |
| Measured | — | merge → source fetched 38–56 s; merge → rollout done 75–96 s; fresh node → app Ready 4 min 11 s |

### Already in project42 and reused as is

- **Drill hooks in the app** (built for this brief): `/debug/alloc?mb=N` holds N MiB with
  every page touched (cap 4,096 MiB, `409` above it), gauge `drill_alloc_bytes`; with
  `HEALTH_FAIL_FILE` present `/health` returns `503`. Both only with `DRILL_HOOKS=on`.
- **App metrics**: `http_requests_total{method,path,code}`,
  `http_request_duration_seconds` (histogram, so latency can be shown), `app_info{version}`.
- **Limits**: memory limit `128Mi`, 2 replicas, `maxUnavailable: 0`, probes on `/health`.
- **`tools/acceptance_node.sh`**: the pattern for node-side scripts — read-only, UTC
  timestamps, `chronyc tracking` in the log, polls every 2 s. `evidence.sh` and every
  `verify.sh` start from it.
- **The git flow for `bad-release`**: `main` only through PRs, rebase merges,
  `verify-digest` required, rollback by `git revert` measured at 75 s.
- **`.claude/agents/public-repo-security.md`** and the bootstrap pattern (local state,
  `gh_commands` output, secrets for anything with the account ID).

### Gaps against the brief

1. **Memory.** kube-prometheus-stack does not fit next to k3s on 2 GiB.
2. **No helm-controller.** A `HelmRelease` needs it; Flux was exported without it, and
   `verify-digest` allows only `source|kustomize-controller` images in `deploy/flux-system`.
3. **Pod Security.** The node enforces `baseline` in unlabelled namespaces;
   node-exporter needs `hostNetwork`, `hostPID` and `hostPath`, which `baseline` rejects.
4. **No SSM Run Command path.** The node role is Session Manager only, the CI apply role
   cannot create SSM documents, and there is no `rl-operator`.
5. **Drill hooks are off**, and `tools/ci-smoke.sh` asserts that (`/debug/alloc` → 404).
6. **No traffic**, so an error rate has no denominator.
7. **`app-reconciler`** may manage only Deployments and Services in `app`, so a
   `ServiceMonitor` cannot live in `deploy/app/`.
8. **The image is distroless** (no shell, no curl). Anything that calls the app from inside
   the cluster runs the app image with `/usr/bin/python -c`.
9. **The GitRepository `ignore`** lists the synced directories; `deploy/monitoring/` must be added.
10. **The node runs 24/7.** project42 has no on/off. An `m7i-flex.large` around the clock
    uses the free plan credit fast, and Brief 4 (project44/PLAN.md) expects
    `tools/session.py start|stop` from this brief.

### What Brief 4 expects from this brief (project44/PLAN.md)

| Expected | Here |
|---|---|
| `tools/session.py start\|stop` (wraps `session.yml`, waits for the node) | Phase 1 |
| node-exporter textfile: hostPath `/var/lib/node_exporter/textfile`, mounted read-only at `/host/textfile`, `--collector.textfile.directory=/host/textfile` | Phase 2, same paths |
| Prometheus, Alertmanager, rules in `deploy/monitoring/` | Phase 2–3 |
| Alertmanager with a receiver the owner actually sees | D1: none in Brief 3, added in Brief 4 |
| `rl-drill <drill> <step>`, a record per run in `results/` | Phases 4–6 (steps `inject`/`verify`/`cleanup`, as this brief names them; Brief 4 adapts) |
| `runbooks/`, ADR template (ADR 0003), `docs/learning-log.md`, CLAUDE.md push gate | Phases 1, 3 |

## 1. Decisions

| Topic | Decision | Why |
|---|---|---|
| Repository | New public repo `pdobesh/project43`: a copy of project42 at `754ea1a` (origin/main) with a fresh git history; no `.venv`, state or `terraform.tfvars`; `project42` → `project43` everywhere | One repo per brief; Brief 4 does the same with this tree. Flux syncs one repo, so the drills, runbooks and `HelmRelease` must be in it |
| Bootstrap | Own `infra/bootstrap` (prefix `project43`, `create_oidc_provider = false`, local state) | Same pattern as project42 |
| Node | `m7i-flex.large` (free-tier eligible in eu-north-1), root gp3 30 GB, AL2023 | 8 GiB as the brief says; 30 GB leaves room for the 1 GiB drill image |
| On/off | `node_enabled` (count 0/1, default `false`) like projekt41; `session.yml start\|stop` in env `infra`; nightly `reaper.yml` in env `cleanup` (no reviewers, branch `main` only) with its own role `project43-cleanup`: everything the plan role reads, `ec2:TerminateInstances` only on instances tagged `Project=project43`, `s3:PutObject` on the state key, explicit Deny on every create, start and `iam:PassRole`; it runs `terraform apply -var=node_enabled=false`. `concurrency: terraform-project43` in every Terraform workflow. `tools/session.py` wraps `session.yml` | Cost, and Brief 4 needs it. The reaper runs unattended, so its role cannot create anything (same as projekt41's `gha-cleanup`); the apply role is never trusted without the `infra` reviewer. Every start is a fresh node that converges from git (measured 4 min in Brief 2, more with monitoring) |
| project42 node | Owner destroys it after the project43 node runs | Two nodes double the cost; project42 stays as evidence in git |
| Flux | Re-export v2.10.2 with `helm-controller`, pin its digest like the other two | `HelmRelease` |
| Monitoring namespaces | `monitoring` with `enforce: baseline`, `warn`/`audit: restricted` (Prometheus, Alertmanager, Grafana, operator, kube-state-metrics); node-exporter alone in `monitoring-node` (`prometheus-node-exporter.namespaceOverride`) with `enforce: privileged` | Only node-exporter needs host access, so only its namespace drops Pod Security |
| Chart | `kube-prometheus-stack`, exact version pinned at implementation, `HelmRepository type: oci` (`ghcr.io/prometheus-community/charts`); every image in the values pinned by digest (prometheus, alertmanager, operator, config-reloader, kube-state-metrics, node-exporter, grafana and its sidecar); every Service `type: ClusterIP` | Pinned source and images: a re-pushed tag on a pod with `hostPID`/`hostNetwork` would be root on the node |
| Grafana | `admin.existingSecret: grafana-admin`, created on the node by `user_data` from `openssl rand` (never in git, `user_data` or a log); `rbac.namespaced: true`, sidecar watches `monitoring` only | The chart's default admin password is public; the default sidecar may list Secrets cluster-wide |
| Traffic | `loadgen` Deployment in `app`: the app image (already attested, by digest) running a Python loop against `app:80/work`, exporting `loadgen_requests_total{code}` | Error rate needs requests and a client view; no new image, so `verify-digest` and `digest-only` stay unchanged |
| Drill hooks | `DRILL_HOOKS=on` in `deploy/app/deployment.yaml`; `ci-smoke.sh` checks the hooks are bounded (`mb=0` → 400, `mb=1` → 200) instead of off | `/debug/alloc`; reachable only inside the cluster (no ingress) |
| Scripts on the node | `node/` and `drills/` → `/opt/rl` (root:root, 0755), installed by `user_data` and by the SSM document `rl-sync` from the commit Terraform was applied from (SHA baked into the document content). The SHA comes only from `github.sha` of the apply job on `main`, passed through `env:`; the Terraform variable is validated `^[0-9a-f]{40}$`; download over HTTPS. The apply role may `ssm:SendCommand` only `document/rl-sync` on instances tagged `Project=project43`, never `AWS-*`; the workflow log shows the command status, not its output | Fixed scripts at a pinned commit, no free-form parameter. Fork commits are reachable through this repository's URLs, so the SHA must never come from an input |
| Operator | IAM role `rl-operator` (bootstrap), trusted only for the owner's exact IAM user ARN (no `:root`, no GitHub), `MaxSessionDuration` 3600, assumed from the owner's own profile via `source_profile`; no MFA condition (owner's decision, 2026-12-15). Claude keeps reading with `default` (`claude-ro`) and never uses `rl-operator` | No new access keys |
| Evidence | Raw output goes to `results/raw/<run>/` (gitignored). Only the output of `tools/redact.py` goes to `results/evidence/<run>/`: it masks 12-digit numbers, `arn:aws:…`, access key IDs, e-mail addresses and public IPv4 (keeps RFC 1918, 100.64/10, 169.254/16). The same patterns are checked by a local pre-commit hook on `results/` and by `drills.yml` | Evidence is public; a boto3 `AccessDenied` message alone contains the account ID |
| Timestamps | On the node, UTC (`date -u +%FT%T.%3NZ`); alert times from Prometheus, not from polling | One clock (chrony, Amazon Time Sync), no network delay in the numbers |
| Commands for the owner | bash for WSL, `/mnt/c/...` paths | The app's terminal panel is WSL |

**D1 (decided by the owner, 2026-12-15): Alertmanager receiver: none in Brief 3.** The
brief does not need one: `drill.py` reads alerts from the API. Brief 4 adds a receiver the
owner sees. Rejected for now: (b) email through SES (needs a verified address and IAM
for the node); (c) a push service such as ntfy (a topic URL is a secret in a public repo).

## 2. Target layout (additions to project42)

```
CLAUDE.md               push gate (security agent), rules for this public repo
infra/bootstrap/        + rl-operator and project43-cleanup roles; apply role may manage
                          ssm document/rl-*; allowed_instance_types = ["m7i-flex.large"]
infra/main.tf           + node_enabled (count), root 30 GB
infra/ssm.tf            rl-drill, rl-evidence, rl-sync (aws_ssm_document, Command)
infra/user_data...      + /opt/rl, /var/lib/node_exporter/textfile
deploy/flux-system/     + helm-controller, Kustomization "monitoring", ignore list
deploy/monitoring/      namespaces (monitoring, monitoring-node), HelmRepository, HelmRelease, PrometheusRule,
                        ServiceMonitor (app, loadgen), tests/ (promtool)
deploy/app/             + loadgen Deployment, DRILL_HOOKS=on
node/                   drill.sh, evidence.sh (dispatchers), lib.sh
drills/disk-full/       inject.sh verify.sh cleanup.sh expected.json README.md
drills/oom-kill/        ...
drills/bad-release/     ...  + broken.patch (the prepared change)
tools/session.py        start|stop, waits for the node
tools/drill.py          boto3, profile rl-operator
tools/redact.py         masking for evidence (account IDs, ARNs, keys, e-mails, public IPs)
tools/results_table.py
tools/tests/            pytest for the four tools (redact.py with a case per pattern)
runbooks/               disk-full.md oom-kill.md bad-release.md target-down.md
postmortems/TEMPLATE.md  copied to NNNN-<drill>.md in Phase 7
results/                <date>-<drill>-<n>.json, evidence/<run>/ (redacted); raw/ gitignored
docs/adr/0003-ssm-documents-not-a-shell.md, docs/adr/TEMPLATE.md
docs/learning-log.md
```

## 3. Phases

Each phase is one pull request with a checkpoint. CI green before merge, security agent
before every push, rebase merge.

### Phase 1 — New repository, bigger node, on/off

- Copy, rename, fresh history; README says where it came from.
- Copy with `git archive 754ea1a` from project42 (only tracked files: no `.terraform/`,
  state, tfvars or `gh_commands` output); keep this folder's own `CLAUDE.md`, `.claude/`,
  `.gitignore` and `.pre-commit-config.yaml`.
- Owner: create the repo (email privacy on), environments `infra` (reviewer: owner, branch
  `main`) and `cleanup` (no reviewers, branch `main`), ruleset (PR only, rebase merge,
  required checks), bootstrap apply, run the printed `gh` commands. Pushes that touch `.github/workflows/` go through the WSL `gh`
  (the Windows `gh` lacks the `workflow` scope).
- `app.yml` builds and attests `ghcr.io/pdobesh/project43`; digest bump by PR.
- `node_enabled`, `session.yml`, `reaper.yml`, `tools/session.py`.

Checkpoint: `session.py start` → node `m7i-flex.large` Ready, Flux syncs `project43`, app
Ready; `session.py stop` → no instance. Owner destroys the project42 node.

### Phase 2 — Monitoring

`HelmRelease` values (the important ones):

```yaml
kubeEtcd: {enabled: false}
kubeControllerManager: {enabled: false}
kubeScheduler: {enabled: false}
kubeProxy: {enabled: false}
defaultRules:
  disabled: {TargetDown: true}      # replaced by ours (for: 1m, runbook_url)
prometheus:
  prometheusSpec:
    retention: 2d
    retentionSize: 3GB
    ruleSelectorNilUsesHelmValues: false
    serviceMonitorSelectorNilUsesHelmValues: false
    resources: {requests: {cpu: 100m, memory: 400Mi}, limits: {memory: 1Gi}}
    storageSpec: local-path PVC 5Gi
alertmanager: small requests; no receiver (D1)
grafana: small requests, default dashboards on
prometheus-node-exporter:
  namespaceOverride: monitoring-node   # the only privileged namespace
  extraArgs: [--collector.textfile.directory=/host/textfile]
  extraHostVolumeMounts:
    - {name: textfile, hostPath: /var/lib/node_exporter/textfile,
       mountPath: /host/textfile, readOnly: true}
```

Access: Session Manager to the node and `k3s kubectl port-forward`, or SSM port forwarding
to the Grafana ClusterIP. Nothing is exposed. node-exporter uses `hostNetwork` and listens
on port 9100 of the node: the security group has no ingress rule, and the Phase 2 checkpoint
confirms that.

As implemented (PR 4): chart 96.2.2 through an `OCIRepository` pinned by digest and
`HelmRelease.chartRef` (stronger than a `HelmRepository`, which pins only the version);
the namespaces live in `deploy/namespaces/monitoring.yaml` with `app`'s, applied by the
Kustomization `policy`, and both carry the digest-only label; the operator's admission
webhook and its certificate Job are off (two images fewer; Phase 3 checks rules with
promtool); the Kustomization `monitoring` runs as `monitoring-reconciler` (HelmRelease
and OCIRepository in `monitoring` only); kube-state-metrics has no `secrets` and
`configmaps` collectors; `gitops` runs the stack in kind and checks pods, digests,
Services, host access, Grafana's Secret and RBAC, scrape targets and the textfile
collector. Left for later (security review, low): NetworkPolicies in `monitoring` and
`app` (project42 PR 14 came after the copy), cosign verification of the Flux and chart
images, an allowlist instead of the deny-list for the HelmRelease values keys.

Public-repository audit (2026-12-15, PASS, nothing leaked in the tree, the history or 44
run logs); its five low findings are fixed in PR 5: `terraform plan` errors are masked
like the apply's; the apply role may not modify instance attributes at all (the node
is only ever replaced); an admission policy allows only `ClusterIP` Services in the
labelled namespaces; the `secrets-scan` workflow runs gitleaks with this repository's
rules over the whole history (rules from `main` on pull requests; to be added as the
required check `gitleaks` by the owner); the ClusterIP-only policy also forbids
`externalIPs`; `tools/acceptance_node.sh`
runs with `pipefail`, an array for the kubectl command and digest-checked arguments.
The IAM change needs the owner's bootstrap apply. The kind
run showed that every pod in `monitoring` meets Pod Security `restricted`, so that
namespace enforces `restricted` (not `baseline` as planned).

Checkpoint: after 5 min idle only `Watchdog` (and `InfoInhibitor`) fire; all targets up;
default dashboards have data; a test file in the textfile directory appears as a metric.
(Planned as 30 min; shortened to 5 min by the owner on 2026-12-16 to keep node time
short. Our rules all have `for: 1m`, so 5 minutes shows them; chart rules with a longer
`for` (up to 15 min and more) are not covered by a 5-minute check.)

### Phase 3 — Alert rules and runbooks

| Alert | Expression (sketch) | Golden signal |
|---|---|---|
| `AppHighErrorRate` | `sum(rate(loadgen_requests_total{code!~"2.."}[1m])) / sum(rate(loadgen_requests_total[1m])) > 0.05` | errors |
| `AppPodRestarting` | `increase(kube_pod_container_status_restarts_total{namespace="app"}[3m]) > 0` (5m until PR 13) | saturation (memory), errors |
| `DrillFilesystemAlmostFull` | `node_filesystem_avail_bytes{mountpoint="/var/lib/rl-drill"} / node_filesystem_size_bytes{...} < 0.10` | saturation |
| `TargetDown` | `up == 0` per job and namespace | availability |

All `for: 1m`, with `severity`, `summary`, `description` and
`runbook_url: https://github.com/pdobesh/project43/blob/main/runbooks/<name>.md`.
Latency (`http_request_duration_seconds`) and traffic (`rate(http_requests_total)`) are on a
dashboard, not alerted; the understanding check answers that honestly.

`promtool test rules`: each rule fires exactly `for` after its condition, not before.

As implemented (PR 6):

- Rules and monitors live in `deploy/alerts/`, applied by a separate Flux Kustomization
  `alerts` that depends on `monitoring`: their kinds are CRDs from the chart, so they
  cannot be applied in the same Kustomization as the HelmRelease on a fresh cluster.
  It runs as `monitoring-reconciler`, whose Role now also allows `prometheusrules`,
  `servicemonitors` and `podmonitors` in `monitoring` (nothing else).
- `loadgen` comes with this phase (planned under Decisions, Traffic): without it
  `AppHighErrorRate` has no data. It runs the app image from the same kustomize
  `images:` entry, so a digest bump moves both.
- The app is scraped through its Service (`ServiceMonitor`), so the bad-release drill
  shows as `TargetDown` as well as client errors; `loadgen` through a `PodMonitor`.
- `AppPodRestarting` sums per pod and only counts the container `app` (a restarting
  `loadgen` is not an app restart). `TargetDown` is `count by (namespace, job)`.
- Runbooks are named after their alerts (`runbooks/<alert-in-kebab-case>.md`), not
  after the drills as the target layout sketched: an alert can have causes other than
  its drill. Each lists the drill that triggers it under "Known causes".
- Tests are in `tests/alerts/` (outside the Flux path). The new workflow `monitoring`
  (job `rules`) runs promtool 3.17.0 (checksum-verified, the same release as the
  cluster's Prometheus) and checks what `deploy/alerts` may contain; `verify-digest`
  rejects any workload there. The rest of the planned `monitoring.yml` (kubeconform,
  render checks) is already covered by `verify-digest` and `gitops`.
- Owner: add `rules` to the ruleset's required checks after its first run. Until then
  its limits on monitors (no credentials, TLS, relabelling or other namespaces: a monitor
  in `monitoring` could otherwise send Secrets of that namespace or Prometheus's token to
  any address) only advise. `verify-digest` also rejects the chart values that add
  monitors or scrape configs (`additionalServiceMonitors`, `additionalScrapeConfigs`, …).
  Not done: `arbitraryFSAccessThroughSMs.deny`, which would also reject the chart's own
  kubelet and API server monitors (they read the service account token file).

Checkpoint: CI green (promtool tests, kind: rules healthy, targets up, no alert firing);
on the next node session the same on the real node, together with the open Phase 2
idle check.

### Phase 4 — SSM documents and node scripts

- `rl-drill`: `Drill` ∈ {`disk-full`, `oom-kill`, `bad-release`},
  `Action` ∈ {`inject`, `verify`, `cleanup`} → `/opt/rl/drill.sh "{{Drill}}" "{{Action}}"`.
- `rl-evidence`: `Profile` ∈ {`cluster`, `pod`, `node`, `alerts`, `changes`},
  `Pod` default `none`, `allowedPattern ^[a-z0-9-]{1,63}$` → `/opt/rl/evidence.sh`.
  The `pod` profile is fixed to namespace `app`. No profile runs `env`, `printenv`,
  `kubectl get secret`, `-o yaml` or `describe` of Secrets, reads `/etc/rancher/k3s/`, or
  calls `journalctl` without a unit filter.
- `rl-sync`: no parameters; installs `node/` and `drills/` of the pinned commit.
- Each profile prints at most ~4,000 characters (`head -c`, `tail -n`), as JSON lines.
- `rl-operator`: `ssm:SendCommand` only on these three documents and on instances tagged
  `Project=project43`; `ssm:GetCommandInvocation`, `ssm:ListCommandInvocations`,
  `ec2:DescribeInstances`.

Checkpoint: each profile runs from the owner's laptop; `AWS-RunShellScript` is denied for
`rl-operator`.

As implemented (PR 7):

- The documents are `project43-rl-drill` (parameters `Drill`, `Step`) and
  `project43-rl-evidence` (`Profile`, `Pod`), and the role is `project43-rl-operator`: the
  project prefix keeps Brief 4's copy from colliding in the same account.
- They are created by **the bootstrap** (`infra/bootstrap/operator.tf`, applied by the
  owner), not by CI in `infra/ssm.tf`: their content is static, so the CI apply role needs
  no SSM rights at all.
- **No `rl-sync`.** Every session start creates a fresh node at the commit of that run
  (`user_data_replace_on_change`), and user_data installs `node/` and `drills/` from that
  same commit into `/opt/rl` (root:root, others read-only). A newer script means a new
  session (about 2 minutes), so no SHA has to reach a running node and the apply role
  never sends commands.
- `rl-operator` is trusted only by `operator_principal_arn` (an IAM user ARN, validated;
  in the gitignored tfvars). It may `ssm:SendCommand` only the two documents, only to
  instances tagged `Project=project43` (`ssm:resourceTag/Project`), and read results;
  any other document, sessions and document changes are denied explicitly.
  No MFA condition (owner's decision, see Decisions). The result reads
  (`ssm:GetCommandInvocation`, `ssm:ListCommands`) have no resource-level permissions,
  so the role can read the output of any command in the account; there are no others.
- `Pod` is a DNS-1123 label (`^[a-z0-9]([-a-z0-9]{0,61}[a-z0-9])?$`), in the document
  and the script: a value starting with `-` would reach kubectl as an option.
- `node/lib.sh`: JSON lines (`emit`), sections cut to a byte budget each (`section`), so
  every profile stays near 4,000 characters; `node/drill.sh` takes a lock (one step at a
  time) and answers exit 3 until Phase 5 adds the steps. user_data installs `jq` and
  `lsof`.
- `gitops` (required check `flux`) runs shellcheck, refuses `env`, `printenv`,
  `journalctl`, `describe`, `get secret`, `-o yaml` and the k3s config path in the
  scripts, and runs every profile against the kind cluster through a `k3s kubectl` shim:
  exit 0, JSON lines, an end record, at most 4,500 characters; bad arguments exit 2.
- Owner: bootstrap apply with `operator_principal_arn`, then the `[profile
  project43-rl-operator]` block from the output in `~/.aws/config`. Claude never uses
  that profile.

Checked on the node (2026-12-16, owner's session, outputs redacted by the drill runner):

- Phase 1: node `Ready`, all five Flux Kustomizations and the HelmRelease `True`, app (2
  pods) and loadgen running with 0 restarts.
- Phase 2/3: about 1 h 50 min after start only `Watchdog` was active, and the 30-minute
  `ALERTS` history held nothing else. A test file in the textfile directory appeared as
  `rl_textfile_test 1` from node-exporter. Dashboards were not opened.
- Phase 4: `check-denied` reported `AWS-RunShellScript` denied for the operator role;
  every evidence profile exited 0, between 0.5 and 2.1 kB (`cluster` 2,127 B, `node`
  1,748 B, `changes` 1,447 B, `pod` 1,089 B, `alerts` 539 B).
- Found and fixed (PR 12): the evidence subcommand's positional argument overwrote the
  AWS `--profile`; a missing `aws` on PATH now gives a one-line error.

### Phase 5 — Drills

**disk-full**: `inject` checks ≥ 3 GiB free on `/`, creates a 1 GiB ext4 image, mounts it at
`/var/lib/rl-drill`, starts `systemd-run --unit rl-drill-holder` that opens a file, fills it,
deletes it and keeps the descriptor. `verify` shows `df` vs `du` and `lsof +L1`. `cleanup`
stops the unit, unmounts, removes the image; every step tolerates "already gone".

**oom-kill**: `inject` picks one app pod and runs a one-off pod (app image by digest,
restricted securityContext, namespace `app`) whose `/usr/bin/python -c` calls
`http://<pod IP>:8080/debug/alloc?mb=32` until the connection drops — the pod IP, not the
Service, so every call hits the same container. Flux does not prune the one-off pod (not in
its inventory). `verify` shows `lastState.terminated.reason=OOMKilled`, `exitCode=137`,
restart count +1. `cleanup` deletes the injector pod and waits for 2/2 Ready.

**bad-release**: the prepared branch (`drills/bad-release/broken.patch`) changes the `app`
Service `targetPort` to a port nothing listens on. It passes CI (valid YAML, same digest),
Flux applies it, the Service has endpoints but every connection is refused: `loadgen` errors
rise and the app's scrape target goes down. Fixed by `git revert` through a PR. Run once.

Hypotheses (each drill README, before the first run):

| Drill | Alert | Expected detection |
|---|---|---|
| disk-full | `DrillFilesystemAlmostFull` | scrape 30 s + eval 30 s + `for` 1 m ≈ 1.5–2 min after inject |
| oom-kill | `AppPodRestarting` | kube-state-metrics scrape + eval + 1 m ≈ 1.5–2 min after the kill |
| bad-release | `AppHighErrorRate`, `TargetDown` | merge → applied 75–96 s (measured in Brief 2) + rate window + 1 m ≈ 3–4 min after merge |

As implemented (PR 9):

- **bad-release is a change on the node, not a merge.** The pull request with
  `broken.patch` cannot pass: the required check `flux` runs the commit in kind and fails
  when the app's targets are down and loadgen gets no answers (owner's decision,
  2026-12-16). `inject` suspends Flux's Kustomization `app` and sets the Service's
  `targetPort` to 8081 (drift); `cleanup` resumes Flux, which restores git's state. It
  is scripted like the other two and can run three times. The PR with `broken.patch` is
  opened once by hand to show CI stopping it. Its hypothesis: both alerts within
  2–2.5 min of `injected`, resolved within 1.5 min of `mitigated`.
- Every step prints events (`inject_start`, `injected` = t_inject, `mitigated` =
  t_mitigated, `cleaned`, `state`, `health`, `error`), listed in `drills/README.md`.
  `oom-kill`'s `injected` also carries `killed_at`, the kubelet's time of the kill.
- `health` (in `node/lib.sh`, printed by every `verify`): node Ready, app and loadgen
  fully ready, every Flux Kustomization that is not suspended Ready, and nothing left
  over (mount, image, unit, injector, changed Service, suspended `app`).
- `expected.json`: alerts, `detect_from`, expected and maximum seconds to firing and to
  resolved, the hypothesis in words. `oom-kill` resolves only when the restart leaves
  the 3-minute window (about 3.5 min), whatever cleanup does (was 5 minutes; shortened in
  PR 13 to keep Phase 7 short).
- `disk-full` leaves 4 % free (the alert is under 10 %), with `-m 0` so no blocks are
  reserved; `oom-kill`'s injector has a 64 MiB limit, no token and a 300 s deadline.
- `DRILL_HOOKS=on` in `deploy/app`; `ci-smoke.sh` checks `mb=0`, `x` and `4097` → 400,
  `mb=1` → 200. Deferred (low, gate 2026-12-16): the hook's cap is 4,096 MiB, far above
  the 128 MiB limit, and without NetworkPolicies any pod in the cluster can call it; a
  lower cap needs a new image (with the NetworkPolicies already deferred).
- The disk-full holder runs sandboxed (`ProtectSystem=strict`, writes only to the drill
  mount, no network). bad-release patches with the field manager `rl-drill`, so Flux's
  self-managing Kustomization does not take over and clear `suspend` mid-drill.
- `gitops` (required `flux`): each drill has its three steps, a README and an
  `expected.json` whose alerts exist in `deploy/alerts`; `broken.patch` still applies. In
  kind, `oom-kill` and `bad-release` run together and their three alerts must fire
  within the maximum of `expected.json` (the times go to the job summary); `disk-full`
  runs as root on the runner (loop mount, transient unit); `inject` twice is refused,
  `cleanup` twice is fine, and `verify` reports `health ok` after every cleanup.

### Phase 6 — Tools

`tools/drill.py <drill> [--run N]`:

1. `rl-evidence` `cluster`, `alerts` (before).
2. `rl-drill inject` → `t_inject` from the script's own output.
3. Poll `rl-evidence alerts` every 10 s until the expected alert fires (timeout).
4. `rl-drill cleanup` → `t_mitigated`; `rl-drill verify`.
5. Wait until the alert is gone.
6. Read `t_alert_pending`, `t_alert_firing`, `t_resolved` from Prometheus (`ALERTS` range
   query over the run window) through the `alerts` profile.
7. Write every raw output to `results/raw/<run>/` (gitignored), pass it through
   `tools/redact.py` into `results/evidence/<run>/`, and write
   `results/<date>-<drill>-<n>.json` from the redacted data only.

`bad-release` uses `--manual`: the tool records times and evidence; the owner merges the PR
and the revert.

`tools/results_table.py` rewrites the table between markers in `README.md`: per drill and
interval (inject→firing, firing→mitigated, mitigated→resolved) median, min–max, n.

As implemented (PR 10):

- `tools/drill.py run <drill>` follows the seven steps; `evidence <profile>` prints one
  profile redacted; `check-denied` is the Phase 4 checkpoint (`AWS-RunShellScript` must
  be denied for the operator role). It uses **the AWS CLI, not boto3**, like
  `tools/session.py`: standard library only, no new dependency to pin.
- **No `--manual`**: bad-release is scripted since Phase 5.
- Alert times from Prometheus: pending = the alert's `activeAt` (seen in the 10 s polls),
  firing = `activeAt` + 1 minute (every rule has `for: 1m`, checked by a test), resolved
  = end of the firing interval in the `ALERTS` history, now queried in 10 s steps
  (`node/evidence.sh`). `run` refuses to start while an expected alert is active, and
  runs cleanup if inject fails.
- Results: `results/raw/<run>/` (gitignored) → `tools/redact.py` →
  `results/evidence/<run>/` → `results/<run>.json` built from the redacted files only.
  Errors from the AWS CLI are redacted before they are printed (an `AccessDenied` names
  the account).
- `tools/redact.py`: ARNs (also URL-encoded), access key IDs, 12-digit numbers, GitHub
  and k3s tokens, private keys, values of *secret*/*token*/*password*/*authorization*
  keys (camelCase too) and after Bearer/Basic, e-mail addresses, instance IDs, public
  IPv4 (also dashed) and IPv6, and the values in `RL_REDACT_LITERALS` (the account ID
  and bucket name, set only in the owner's shell). JSON lines are decoded and masked
  string by string, so a value after a `\n` escape is caught. A test case per pattern
  and for what must be kept. `--check` lists file, line and kind, never the text.
- **One workflow `drills.yml`** (job `results`) instead of `drills.yml` and `docs.yml`:
  `redact.py --check results`, no `results/raw/` in git, every result has its evidence,
  `results_table.py --check`. Shellcheck and the `expected.json` schema already run in
  `gitops`, the `runbook_url` check in `monitoring`, the tools' pytest in `app`. No ruff
  (it would be a new pinned dependency).
- Pre-commit: a local hook runs `redact.py --check` on staged files under `results/`.

### Phase 7 — Owner runs

- `disk-full` ×3, `oom-kill` ×3, `bad-release` ×1, in one session and one loop (README,
  "Running a drill"): about 5 min to start, a 5-minute idle check, about 40 min of drills.
- Follow each runbook by hand, fix what is unclear.
- Write `postmortems/0001-<drill>.md` from `postmortems/TEMPLATE.md`.

As run (2026-12-16, one node session, 20:13–20:40 UTC): all seven runs alerted and
resolved inside the maxima, and `verify` was healthy with no leftovers after each. The
first `bad-release` result said `"resolve": false`: the `after-alerts` history (30 minutes,
all runs) was cut by its byte budget before `TargetDown`. Fixed in the results PR: the
tool falls back to the first poll without the alert, the history covers 15 minutes
without `Watchdog`, firing first, and `drill.py rebuild` recomputes results from
`results/raw` without AWS. The runs were one automated loop, so the runbooks were not
followed by hand (action items in the postmortems).

### Phase 7b — second node session (owner)

What the first session left open (postmortems 0001–0003, action items):

1. Follow each runbook by hand while its alert fires: `drill.py run <drill> --hold` in
   one WSL tab, a Session Manager shell on the node in another. Note in the postmortem,
   per step, what worked as written and what was unclear; fix the runbook in the same PR.
2. `bad-release` twice more (without `--hold`), for a spread.
3. A closing idle check: after the last drill, only `Watchdog` active (5 minutes at most;
   say what a short window misses). `KubePodCrashLooping` may still be pending after
   `oom-kill`: run `bad-release` last and the idle check after it, or wait for it.

Order and time (about 1 hour): start (5 min) → idle check (5) → `disk-full --hold` (6) →
`oom-kill --hold` (6) → `bad-release --hold` (8) → `bad-release` ×2 (8) → idle check (5)
→ `rebuild`, stop. Then: fill the "Diagnosis with the runbook" sections, the new runs in
the table, tick the last acceptance box.

As run (2026-12-17, two node starts): the first node (started 15:49 UTC) was stopped from
outside the pipeline at 18:01 (`User initiated`, no workflow run, cause not established),
so `disk-full-4` was the only drill it held. The owner cleaned up through `session.py
stop`, started a second node (18:50) and ran `oom-kill-4` (`--hold`), `bad-release-2`
(`--hold`) and `bad-release-3` and `-4`; all alerts fired and resolved inside the maxima.
The runbooks were followed by hand for `disk-full`, `oom-kill` and `bad-release`; findings
are in postmortems 0001–0003 and the runbooks. Findings about the tool: an Enter typed
before the hold started ended it at once (`oom-kill-4` held 0 s; fixed, input typed ahead
is discarded), and the tool checks only the drill's own alerts before the inject, so
`bad-release-2` began with another drill's alert firing. Two drills the owner ran on the
same node in parallel ran from the `drills-confusers` work: `health-check-fail-1` (no
result file is kept; its alert shows in the evidence of `bad-release-2`) and
`disk-full-visible-1` (result and evidence in `results/`, no postmortem yet). The idle checks at the start (18:55 and 19:35) showed
only `Watchdog`; the closing check at 20:54 did not, because a `disk-full` drill was
running, so the last acceptance box stayed open.

As run (2026-12-18): a node ran from 11:46 UTC (start run `50284786275`). The stop was
requested at 15:19 and approved after 16:18. In between, at 16:03 UTC (the node was idle:
the last drill ended about 15:06), the owner's `drill.py evidence alerts` showed
only `Watchdog` active and an empty history, and `evidence cluster` showed the node and all
five Kustomizations and the HelmRelease `True`, app ×2 and loadgen `Running` with 0
restarts. That is one reading, not two five minutes apart; the idle time before it (about
an hour) covers what a five-minute window would. Chart rules with a 15-minute `for` would
not show in a short window, but none was pending or active. A second node was launched at
16:33 and stopped by run `50344615898` at 17:01. On 2026-12-21 no instance and no volume of
the project existed.

## 4. GitHub Actions

| Workflow | Change |
|---|---|
| `infra.yml` | also plans `ssm.tf`; after apply runs `rl-sync` |
| `session.yml` | new: start/stop the node; env `infra`, apply role |
| `reaper.yml` | new: nightly stop; env `cleanup`, role `project43-cleanup` (cannot create) |
| `gitops.yml` | kind test also waits for `monitoring` (runner has 16 GB), or suspends it if too slow |
| `app.yml` | `ci-smoke.sh` checks bounded drill hooks instead of "off" |
| `verify-digest.yml` | allows `helm-controller`; `deploy/monitoring` renders no raw workloads |
| `monitoring.yml` | new: `helm template` with the values, kubeconform with CRD schemas, `promtool check rules`, `promtool test rules`; fails if the render has a NodePort, LoadBalancer, Ingress, an image without a digest, or host access outside `monitoring-node` |
| `drills.yml` | new: shellcheck, ruff, pytest, `expected.json` schema, redaction patterns over `results/` |
| `docs.yml` | new: every `runbook_url` matches a file; `results_table.py --check` |

## 5. Acceptance (from the brief)

- [x] Two scripted drills ×3, `bad-release` ×1, all result files exist.
- [x] README table generated from the result files (`drills.yml` checks it).
- [x] Every `runbook_url` opens a real runbook (four rules, four files; checked in CI).
- [x] After `cleanup`, `verify` reports a healthy node and cluster (7 of 7 runs).
- [x] No false alerts when idle (Phase 2 checkpoint, 5 min, repeated at the end). The
  start checks passed (only `Watchdog`, in both sessions); the check at the end passed on
  2026-12-18 (one reading after an hour of idle, see Phase 7b, "As run").

## 6. Risks

- Budget alerts: the owner checks that the budget's email recipient is verified before
  running a bigger node.
- The account's credit is limited; on/off keeps the node cost to drill hours.
- Inline SSM output: `GetCommandInvocation` returns up to 24,000 characters, the console
  2,500; profiles stay near 4,000 by design.
- Prometheus on 8 GiB with 2-day retention: ~0.5–1 GiB; watch it.
- Chart default rules may fire during drills (`KubePodCrashLooping`, `NodeFilesystem*`);
  that is expected, not false. Idle must be clean.
- Grafana admin password lives in a cluster secret; never printed in public logs.
- Claude must not start drills: its deny rules block `rl-operator`, `tools/drill.py` and
  `ssm send-command` (added before Phase 4).
