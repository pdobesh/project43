# project43 — Drill lab

Brief 3: monitoring with alerts that link to runbooks, and fault drills that are scripted,
measured and repeatable. The plan and its status are in [PLAN.md](PLAN.md).

This repository starts as a copy of
[pdobesh/project42](https://github.com/pdobesh/project42) (Brief 2, "GitOps with a passport")
at commit `754ea1a`, with a fresh history. Until Phase 1 is done, the text below still
describes the Brief 2 system; [docs/acceptance.md](docs/acceptance.md) is Brief 2's
acceptance record and refers to project42 on purpose. The image digest in
`deploy/app/kustomization.yaml` is project42's until the first `app.yml` run here builds
`ghcr.io/pdobesh/project43` and a digest bump PR replaces it.

A small Python service delivered to k3s on AWS by Flux. The image is deployed by
digest and carries an SBOM and build provenance. A rollback is `git revert`.

| Path | What |
|---|---|
| `app/` | Service (`/health`, `/metrics`, `/work`, drill hooks), pytest, Dockerfile |
| `infra/bootstrap/` | One-time, by the owner: S3 state bucket, GitHub OIDC, IAM roles for CI, node role, network (VPC, subnet, security group), budget alert |
| `infra/` | EC2 node with k3s and Flux in `user_data`, applied by `infra.yml` |
| `deploy/` | kustomize for the app and `loadgen` (`app/`), admission policies (`policy/`), Flux (`flux-system/`), monitoring (`monitoring/`), alert rules and scrape monitors (`alerts/`) |
| `runbooks/` | One runbook per alert, linked from its `runbook_url` |
| `tests/alerts/` | promtool unit tests for the alert rules |
| `.github/workflows/` | *(phase 2+)* app pipeline, digest verification, Terraform plan/apply |

## The service

```powershell
cd app
python -m venv ..\.venv
..\.venv\Scripts\pip install --require-hashes -r requirements.txt
..\.venv\Scripts\pip install -r requirements-dev.txt
..\.venv\Scripts\python -m pytest
```

| Env var | Default | Meaning |
|---|---|---|
| `PORT` | `8080` | Listen port |
| `APP_VERSION` | `dev` | Shown by `/health` and `app_info`; set to the git SHA at build time |
| `DRILL_HOOKS` | `off` | Exactly `on` enables `/debug/alloc` and the health flag file; `deploy/app` sets `on` for the `oom-kill` drill (`ci-smoke.sh` checks the hooks are bounded) |
| `HEALTH_FAIL_FILE` | `/tmp/health-fail` | If it exists (and hooks are on), `/health` returns 503 |

The container runs as UID 10001 and needs only `/tmp` writable (an `emptyDir` in Kubernetes).

## Bootstrap (owner, once)

Prerequisites: an AWS account, admin credentials in your local shell, a **public**
GitHub repository for this code.

**First**, in GitHub: *Settings → Environments*:
- `infra`: **required reviewers** yourself; **deployment branches** only `main`.
- `cleanup`: no reviewers (the nightly reaper runs unattended); only `main`.

Only jobs in those environments can assume the apply and cleanup roles, so these settings
protect AWS write access. Create them before the steps below: the role ARNs are stored
in them, and a job that names a missing environment would create it unprotected.
(For project43 both exist since 2026-12-15, admins cannot bypass them.)

The bootstrap does not create the GitHub OIDC provider (`create_oidc_provider = false`):
projekt41 owns it in this account. Nor does it manage the account's IMDS defaults
(`manage_instance_metadata_defaults = false`): project42's bootstrap does.

```powershell
cd infra\bootstrap
copy terraform.tfvars.example terraform.tfvars   # fill in owner, repo, their IDs, e-mail
terraform init
terraform apply
terraform output -raw gh_commands                # run the printed gh commands
```

The printed commands store the role ARNs and the state bucket name as **secrets**
(they contain the AWS account ID, and Actions logs of a public repository are public:
secrets are masked there), the rest as variables, and finally `AWS_ENABLED=true`,
which turns on the plan and apply jobs. The apply role ARN is a secret of the
environment `infra`, the cleanup role ARN one of `cleanup`, so only jobs in that
environment can read it.

Dependabot pull requests get no secrets, so they stop at `validate`. To see the plan of
a provider update before merging, push an empty commit to its branch
(`git commit --allow-empty -m "run plan"`): the run then belongs to you.

The apply role cannot write IAM or the network; it may launch
only an allowed instance type from an Amazon AMI into the project subnet, and change or
terminate only instances tagged `Project=project43`; the instance must use shared
tenancy and IMDSv2, the root volume encrypted gp3 of at most 30 GB. Neither CI role
has `ReadOnlyAccess`: they read only enumerated EC2 descriptions, attributes (user
data) of the project's own node, the public AMI parameter, the node role and the state,
so a pull request cannot read data in the account. The apply role cannot change the
metadata options of a running node and launches only with IMDSv2 and hop limit 1.
The node role allows Session Manager and nothing else (no SSM parameters).

The roles trust GitHub's immutable OIDC subject
(`repo:owner@<owner id>/repo@<repo id>:...`, see
`gh api repos/<owner>/<repo>/actions/oidc/customization/sub`). A renamed account or
repository keeps working; a new one with a freed name does not match. The plan role
trusts only pull requests, the apply role only the environment `infra`, the cleanup role
only `cleanup`. The cleanup role reads like the plan role, writes the state and can
terminate only instances tagged `Project=project43`; explicit denies stop it from
creating, starting or changing anything.

The environment approval comes before the apply job makes its plan: what you review is
the plan of the pull request. The apply summary lists what was actually planned.

## The node (`infra/`)

One `m7i-flex.large` (2 vCPU, 8 GiB, 30 GB gp3) with Amazon Linux 2023 and k3s, launched
into the subnet and security group from the bootstrap, and only while a session runs. Nothing listens to the internet: the security group has no
ingress rules, Traefik and the service load
balancer are disabled, the Kubernetes API is not exposed. Flux and image pulls are
outbound only. Shell access is SSM Session Manager (`terraform output ssm_session`).
IMDSv2 with hop limit 1 keeps pods away from the node's AWS credentials.

On and off (`node_enabled`, default `false`):

| What | How |
|---|---|
| Start | `python tools/session.py start`: runs `session.yml` with `start` (you approve it in `infra`), then waits until the node runs and its SSM agent is online |
| Stop | `python tools/session.py stop` |
| State | `python tools/session.py status` (read-only AWS calls) |
| Nightly | `reaper.yml` applies `node_enabled=false` with the cleanup role. Scheduled at 23:00 and 02:00 UTC, but GitHub starts both hours late, the second one between 07:05 and 08:05 UTC. These scheduled runs leave a node alone that is younger than three hours; a manual run always stops it |

Every start is a fresh node at the commit of the run: `user_data` installs Flux from that
commit (`git_commit`, a full SHA from `github.sha`, never an input), then Flux syncs
`main`. `infra.yml`, `session.yml` and `reaper.yml` share one concurrency group, so two
Terraform runs never race.

`.github/workflows/infra.yml`: `validate` on every change, `plan` on pull requests
(read-only role), `apply` on `main` in the environment `infra` after your approval.
That apply leaves the node off, so merging a change to `infra/` ends a running session.

k3s is pinned (`k3s_version`) and both the binary and `install.sh` are checked
against SHA256 in `user_data`. To upgrade, update the four `k3s_*` variables together.
The node also installs OS updates on first boot, sets `protect-kernel-defaults`,
enforces Pod Security `baseline` in namespaces without their own label (warns on
`restricted`) and writes an API audit log (metadata only). SELinux stays permissive:
the k3s SELinux policy would come from an unpinned package repository.

The node is replaced, not changed in place: a change to `user_data`, the root volume,
the security group or the default tags takes effect at the next `session.py start`
(the apply role may not modify volumes, network interfaces or tags of a running node).

## Flux (`deploy/flux-system/`)

`gotk-components.yaml` is the unmodified `flux install --export` of Flux v2.10.2
(source, kustomize and helm controllers, network policies on); the kustomization pins
the three controller images by digest. `gotk-sync.yaml` holds what Flux syncs: this public
repository over HTTPS, branch `main`, every minute, with four Kustomizations (prune and
wait): `flux-system` (Flux itself), `policy` (admission policies: images by digest
only, Services `ClusterIP` only; namespaces `app`,
`monitoring` and `monitoring-node` with their labels from `deploy/namespaces/`, the
identities `app-reconciler` and `monitoring-reconciler`), and `app` and `monitoring`,
which wait for `policy`. `monitoring` is applied as `monitoring-reconciler`, which may
manage only the HelmRelease and its OCIRepository in namespace `monitoring`. `app` is applied as `app-reconciler`, which may manage only
Deployments and Services in namespace `app`: a change under `deploy/app/` cannot
create RBAC, cluster-wide objects or pods elsewhere, nor drop the namespace's Pod
Security or digest-only labels. `flux-system` enforces Pod Security `restricted` and
digest-only images too. There is no `flux bootstrap` and no deploy key: Flux only
reads a public repository.

`verify-digest` renders all four trees: `deploy/app` may run only this repository's
attested image, `deploy/policy` no workloads, `deploy/flux-system` only the Flux
controllers from `ghcr.io/fluxcd`, `deploy/monitoring` the chart and every image in
its values by digest.

On first boot the node downloads `main` and runs `tools/flux-install.sh`; from then on
the cluster follows git, so a new node converges with no manual `kubectl`. The
`gitops` workflow runs the same script in kind on every change to `deploy/`, points
Flux at the commit under test, and checks that the policy, the app and monitoring come
up from git alone, with the image digest from git.

To upgrade Flux: export again with the new CLI (verify its checksum), update the three
image digests, open a pull request.

## Monitoring (`deploy/monitoring/`)

`kube-prometheus-stack` 96.2.2 (Prometheus, Alertmanager, Grafana, the Prometheus
operator, kube-state-metrics, node-exporter), installed by Flux's helm-controller from a
`HelmRelease`. The chart comes from `oci://ghcr.io/prometheus-community/charts` through
an `OCIRepository` pinned by digest, and every image in the values is pinned by digest:
the namespaces are selected by the digest-only policy, so an unpinned image is rejected.

| Namespace | Runs | Pod Security |
|---|---|---|
| `monitoring` | Prometheus (2 days, at most 3 GB, 5 Gi local-path volume), Alertmanager, Grafana, operator, kube-state-metrics | `restricted` |
| `monitoring-node` | node-exporter only (hostNetwork, hostPID, host filesystem read-only) | `privileged` |

- k3s runs etcd, the scheduler, the controller manager and kube-proxy inside its own
  binary, so those targets and their alerts are off. The default `TargetDown` alert is
  off too; `deploy/alerts` replaces it (see Alerts below).
- Alertmanager has no receiver yet (decision D1): alerts are read from its API
  (`tools/drill.py`) or its UI. Brief 4 adds a receiver.
- node-exporter's textfile collector reads `*.prom` files from
  `/var/lib/node_exporter/textfile` on the node (created by `user_data`, root only),
  mounted read-only at `/host/textfile`.
- Nothing is exposed: every Service is `ClusterIP`, the security group has no ingress
  rule (node-exporter's port 9100 on the node's own network is not reachable).
- Grafana's admin password is random, created on the node by `user_data` with
  `openssl rand` into the Secret `monitoring/grafana-admin`: never in git, `user_data`
  or a log. Grafana's RBAC is namespaced and its sidecars watch `monitoring` only.
- kube-state-metrics runs without the `secrets` and `configmaps` collectors, so its
  ClusterRole cannot read Secret or ConfigMap data.

Access through Session Manager (owner, on the node):

```bash
sudo k3s kubectl -n monitoring get secret grafana-admin -o jsonpath='{.data.admin-password}' | base64 -d; echo
sudo k3s kubectl -n monitoring port-forward svc/kps-grafana 3000:80
```

To reach it from the laptop, forward a port through SSM
(`AWS-StartPortForwardingSession` to the node's port 3000 while the port-forward runs).

The `gitops` job checks in kind: HelmRelease Ready, all pods Ready and running by
digest, only `ClusterIP` Services, host access only in `monitoring-node`, Grafana's
password from the Secret and no Grafana ClusterRole, kube-state-metrics without access
to Secrets, the limits of `monitoring-reconciler`, every scrape target `up`, and a test
file in the textfile directory exported as a metric. `verify-digest` allows only an
`OCIRepository` from prometheus-community and the `HelmRelease` that uses it, with
read-only host mounts.

To upgrade: new chart tag and digest in `source.yaml`, then the image tags and digests
in `release.yaml` (render the chart with `helm template` and resolve each tag).

## Alerts (`deploy/alerts/`) and runbooks (`runbooks/`)

This project's alerts, applied by the Flux Kustomization `alerts` once `monitoring` is
Ready (their kinds are CRDs from the chart), as `monitoring-reconciler`:

| Alert | Fires when (for 1 minute) | Severity | Runbook |
|---|---|---|---|
| `AppHighErrorRate` | over 5 % of `loadgen`'s requests in the last minute without a 2xx answer | critical | [app-high-error-rate](runbooks/app-high-error-rate.md) |
| `AppPodRestarting` | an `app` container restarted in the last 3 minutes | warning | [app-pod-restarting](runbooks/app-pod-restarting.md) |
| `DrillFilesystemAlmostFull` | `/var/lib/rl-drill` has under 10 % free | warning | [drill-filesystem-almost-full](runbooks/drill-filesystem-almost-full.md) |
| `TargetDown` | a scrape target of a job is down | warning | [target-down](runbooks/target-down.md) |

- Traffic comes from `loadgen` (`deploy/app/loadgen.yaml`): the app image, by the same
  digest, running a short Python loop that calls `app:80/work` twice a second and
  counts the results in `loadgen_requests_total{code}` (`"error"` when no answer
  arrives). The error rate is measured from the client's side.
- Prometheus scrapes the app through its Service (`ServiceMonitor`, so a Service that
  points at the wrong port shows as a target that is down) and `loadgen`'s pods
  (`PodMonitor`).
- Latency (`http_request_duration_seconds`) and traffic are on dashboards, not alerted.
- The `monitoring` workflow (job `rules`) checks the content of `deploy/alerts`: only
  these three kinds in `monitoring`, monitors for namespace `app` without credentials or
  TLS settings, every alert with `for: 1m`, a severity, a summary, a description and a
  `runbook_url` to an existing runbook; then `promtool check rules` and
  `promtool test rules` with [`tests/alerts/`](tests/alerts/alerts.test.yaml): each
  alert fires exactly one minute after its condition starts, not before, and similar
  series that must not alert do not.
- `gitops` checks in kind: the rules are loaded and healthy, the `app` and `loadgen`
  targets are up, `loadgen`'s successful requests reach Prometheus, and none of these
  alerts fires on a healthy cluster.

## Drills over SSM (`node/`, `drills/`)

Two SSM Command documents, created by the bootstrap, run fixed scripts on the node as
root. Nothing takes free-form input:

| Document | Parameters | Runs |
|---|---|---|
| `project43-rl-drill` | `Drill` ∈ disk-full, oom-kill, bad-release, disk-full-visible, health-check-fail; `Step` ∈ inject, verify, cleanup | `/opt/rl/node/drill.sh` → `drills/<drill>/<step>.sh` |
| `project43-rl-evidence` | `Profile` ∈ cluster, pod, node, alerts, changes; `Pod` a DNS-1123 name, not starting with `-` (default `none`) | `/opt/rl/node/evidence.sh` |

- The scripts come from the commit the session started at: user_data installs `node/`
  and `drills/` into `/opt/rl` (root only). A changed script needs a new session.
- Output is JSON lines with UTC timestamps, about 4,000 characters per run at most
  (SSM returns it inline). No profile reads Secrets, the environment or the k3s
  configuration.
- The owner runs them with the role `project43-rl-operator` (bootstrap output
  `operator_aws_config`): only these two documents, only on the project's node. The CI
  roles have no SSM rights.

By hand, from the owner's WSL (`tools/drill.py` below does this for you):

```bash
P=project43-rl-operator
id=$(aws ec2 describe-instances --profile $P \
  --filters Name=tag:Project,Values=project43 Name=instance-state-name,Values=running \
  --query 'Reservations[].Instances[].InstanceId' --output text)
cmd=$(aws ssm send-command --profile $P --instance-ids "$id" \
  --document-name project43-rl-evidence --parameters Profile=cluster,Pod=none \
  --query Command.CommandId --output text)
sleep 5
aws ssm get-command-invocation --profile $P --command-id "$cmd" --instance-id "$id" \
  --query StandardOutputContent --output text
```

The five drills and what each step prints are in
[drills/README.md](drills/README.md); each drill's README holds its hypothesis. The
`flux` check runs all five in kind on every pull request: `oom-kill` and
`bad-release` must fire their alerts within the maximum in `expected.json`, and
`verify` must report a healthy cluster after every `cleanup`.

## Running a drill (owner)

`tools/drill.py` (standard library and the AWS CLI, profile `project43-rl-operator`)
runs one drill end to end and records it. From WSL, with a session running
(`python3 tools/session.py start`):

```bash
cd /mnt/c/pokusy/project43
python3 tools/drill.py check-denied            # AWS-RunShellScript must be denied
python3 tools/drill.py evidence cluster        # any profile, printed redacted
python3 tools/drill.py run disk-full           # inject, wait for the alert, cleanup, record
python3 tools/drill.py run disk-full --hold    # ... but wait for Enter after the alert fires
python3 tools/drill.py snapshot --note "idle"  # evidence of a healthy cluster, nothing injected
python3 tools/drill.py rebuild                 # redact results/raw again, recompute results (no AWS)
python3 tools/results_table.py                 # refresh the table below
```

`run` takes evidence before, injects, polls the alerts every 10 s until every expected
alert fires, cleans up, verifies, waits until the alerts resolve, and takes evidence
after. Alert times come from Prometheus: pending is the alert's `activeAt`, firing is
`activeAt` + the rule's 1 minute, resolved is the end of the firing interval in the
`ALERTS` history. It refuses to start while an expected alert is still active (for
`oom-kill`, about 3.5 minutes after the previous kill). Before the inject it also waits, up to
17 minutes, until `Watchdog` fires (Prometheus is up; a fresh node needs a few minutes) and
the 15-minute alert history holds no other alert, so one run never leaks into the evidence
of the next. Runs in a loop therefore need no `sleep` between them. Once the alerts fire, with
the fault still in place, it also takes one round of what a triage reads: `evidence cluster`,
`changes`, `node` and `pod` for every app pod (`during-*` in `results/evidence/<run>/`). That is
where the signal that separates a confuser from its look-alike lives (`du` against `df` and an
empty `lsof +L1` for `disk-full-visible`, the pod's last state and `Unhealthy` events for the
restarts), and where a `bad-release` shows at all: the Service's target port. The round is the
same for every drill, so the set of files never tells one kind of incident from another. Older
recordings have only `during-node` and `during-pod`, or neither. If a call fails or you press
Ctrl-C from the inject on, the tool runs the cleanup before it stops, and its last lines say
whether the cleanup ran or the fault may still be in place.

`snapshot` injects nothing: it records a healthy cluster (Brief 10's no-incident controls). It
waits for the same quiet start as `run`, then takes the same round (`cluster`, `changes`, `node`,
every app pod) and `alerts` again afterwards. If an alert fired meanwhile it is not a healthy snapshot:
nothing is published (the raw output stays in `results/raw/`). Otherwise the redacted copy is
`results/evidence/<date>-healthy-<n>/`; `--note` is kept in `snapshot.jsonl` and **is published**:
the redaction works by pattern (addresses, IDs, keys), not by understanding, so write a short
description of the load and nothing personal. A failed call of the round stops it
the same way. Read the first real snapshot (it holds the app pod's last log lines) before you
commit it. There is no
`results/<run>.json` and no table row: there is nothing to time. Take them at different moments
(right after boot, idle for a while, after a drill has resolved), because "different load" is
what makes five snapshots worth more than one. `rebuild` does not cover them; to redact one
again, run `python3 tools/redact.py results/raw/<run> --out results/evidence/<run>`.

`--hold` leaves the fault in place once the alerts fire, so the runbook can be followed
by hand in a second Session Manager shell (runbooks/README.md, "Getting to the cluster").
Enter, or 8 minutes, continues with cleanup. The wait is recorded as `held_seconds` and is
part of firing → mitigated, which then is a person's response time. The maxima are not
affected. For `oom-kill` the alert resolves by itself about 3 minutes after the kill, so
there are only about 1.5 minutes in which to diagnose. A `held_seconds` of 480 is the
timeout: nobody pressed Enter, so it says nothing about a response time. Input typed
before the hold starts is discarded, so an early Enter does not end it. Do not run two
drills on the node at once.

The order matters when the recordings are read later, because one drill leaves traces for the next:
a pod's restart count stays, its `Unhealthy` events stay for an hour, and the kernel's OOM line stays as
long as the node. So take the healthy snapshots, the disk drills and `bad-release` first, then
`health-check-fail`, and `oom-kill` last, an hour later. The recordings of 2026-12-23 were made for
`project50`: twelve of the thirteen are evaluation tasks there (`healthy-5` is a spare), most of them
held out, so do not use their evidence to tune an agent, its prompt or its rules. The
recordings of 2026-12-22 lack the profiles `cluster` and `changes` during the fault.

Phase 7 in one go (about 40 minutes of drills; each run waits until its alerts resolve,
so the next one starts clean, and the loop stops at the first failed run):

```bash
for d in disk-full disk-full disk-full oom-kill oom-kill oom-kill bad-release; do
  python3 tools/drill.py run "$d" || break
done
python3 tools/results_table.py
```

| Path | In git | What |
|---|---|---|
| `results/raw/<run>/` | no (gitignored) | everything SSM returned, as is |
| `results/evidence/<run>/` | yes | the same files after `tools/redact.py` |
| `results/<run>.json` | yes | times, seconds per interval, within the maxima, health after cleanup; written from the redacted files |

Before committing, read the evidence: `redact.py` masks account IDs, ARNs, access key
IDs, tokens, private keys and secret values, e-mail addresses, instance IDs and public
IPs, and the pre-commit hook and the `drills` workflow refuse anything it would still
mask in `results/`. Also set, in your shell only, the exact values that must never
appear, so they are masked wherever they are:

```bash
export RL_REDACT_LITERALS="<account ID>,<state bucket name>"
```

## Drill results

Resolved is the last 10-second sample in which the alert still fired, so it can lie a few seconds before
the moment the cleanup reports the fault gone; that gives a small negative value.

<!-- results:begin (tools/results_table.py) -->
Seconds: median (min–max). Generated from `results/*.json`; do not edit by hand.

| Drill | Alert | Runs | Inject → firing | Firing → mitigated | Mitigated → resolved | Within max | Healthy after |
|---|---|---|---|---|---|---|---|
| bad-release | `AppHighErrorRate` | 6 | 86 (84–108) | 63 (12–512) | 53 (37–74) | 6/6 | 6/6 |
| bad-release | `TargetDown` | 6 | 86 (69–108) | 63 (12–512) | 78 (67–104) | 6/6 | 6/6 |
| disk-full | `DrillFilesystemAlmostFull` | 6 | 83 (75–92) | 20 (9–509) | 10 (-4–23) | 6/6 | 6/6 |
| disk-full-visible | `DrillFilesystemAlmostFull` | 3 | 83 (77–86) | 53 (20–95) | 7 (0–23) | 3/3 | 3/3 |
| health-check-fail | `AppPodRestarting` | 4 | 76 (68–96) | 46 (20–77) | 158 (143–174) | 4/4 | 4/4 |
| oom-kill | `AppPodRestarting` | 5 | 89 (82–109) | 27 (11–38) | 60 (50–76) | 5/5 | 5/5 |
<!-- results:end -->

## Deploying a new image (owner)

Every push to `main` that changes `app/` publishes an image and prints its digest in the
`publish` job summary. To deploy it:

```powershell
python tools/bump_digest.py sha256:<digest> --verify
git switch -c deploy-<short>; git commit -am "Deploy <short>"; git push -u origin deploy-<short>
gh pr create --fill
```

`--verify` runs `gh attestation verify` for the provenance and SBOM attestations and
accepts only images signed by `app.yml` on `main`. The `verify-digest` check repeats that
on the pull request. After the merge, Flux deploys the digest. A rollback is
`git revert` of that merge commit, through a pull request like any other change.

Measured on the real node ([docs/acceptance.md](docs/acceptance.md)): a merged digest
change ran in the cluster after 96 s, and its `git revert` after 75 s.

Pods in namespaces labelled `policy/digest-only=true` (namespace `app`) are rejected by
`deploy/policy/` unless every image is pinned with `@sha256:`.

## Security review

`.claude/agents/public-repo-security.md` is a read-only Claude Code subagent for this
public repository. Run it before every push and after any change to workflows, `infra/`,
`deploy/` or the Dockerfile: in Claude Code, ask it to *use the public-repo-security agent*.

Secrets are also checked twice by gitleaks with this repository's rules
(`.gitleaks.toml`: the defaults plus AWS account IDs, ARNs with an account and personal
e-mail addresses): the `pre-commit` hook on every local commit, and the `secrets-scan`
workflow over the whole history on every pull request and push to `main` (also for
commits made without the hook). On pull requests it uses the rules from `main`, fails
on a `.gitleaksignore` and ignores `gitleaks:allow` comments; a change to the workflow
itself still needs the owner's review. Its job `gitleaks` is to become a required check in the
ruleset (owner's step, after its first run on `main`).

The bootstrap state stays local and gitignored. Keep `terraform.tfstate` somewhere safe,
or re-import if lost.
