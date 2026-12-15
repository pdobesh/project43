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
| `deploy/` | kustomize for the app (`app/`), admission policy (`policy/`), Flux (`flux-system/`) |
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
| `DRILL_HOOKS` | `off` | Exactly `on` enables `/debug/alloc` and the health flag file |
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
| Nightly | `reaper.yml` at 23:00 UTC applies `node_enabled=false` with the cleanup role |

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
(source and kustomize controllers only, network policies on); the kustomization pins
both controller images by digest. `gotk-sync.yaml` holds what Flux syncs: this public
repository over HTTPS, branch `main`, every minute, with three Kustomizations (prune and
wait): `flux-system` (Flux itself), `policy` (admission policy, namespace `app` with
its labels from `deploy/namespaces/`, the identity `app-reconciler`) and `app`, which
waits for `policy`. `app` is applied as `app-reconciler`, which may manage only
Deployments and Services in namespace `app`: a change under `deploy/app/` cannot
create RBAC, cluster-wide objects or pods elsewhere, nor drop the namespace's Pod
Security or digest-only labels. `flux-system` enforces Pod Security `restricted` and
digest-only images too. There is no `flux bootstrap` and no deploy key: Flux only
reads a public repository.

`verify-digest` renders all three trees: `deploy/app` may run only this repository's
attested image, `deploy/policy` no workloads, `deploy/flux-system` only the Flux
controllers from `ghcr.io/fluxcd`, everything by digest.

On first boot the node downloads `main` and runs `tools/flux-install.sh`; from then on
the cluster follows git, so a new node converges with no manual `kubectl`. The
`gitops` workflow runs the same script in kind on every change to `deploy/`, points
Flux at the commit under test, and checks that the policy and the app come up from git
alone, with the image digest from git.

To upgrade Flux: export again with the new CLI (verify its checksum), update the two
image digests, open a pull request.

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

The bootstrap state stays local and gitignored. Keep `terraform.tfstate` somewhere safe,
or re-import if lost.
