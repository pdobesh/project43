# project43

Learning project "Brief 3: Drill lab". The plan, phases and decisions are in PLAN.md.
It starts as a copy of project42 (Brief 2) and is copied again by project44 (Brief 4).

This repository is **public**. Every commit on every branch is published and stays in history.

## Security gate

- Run the `public-repo-security` subagent (`.claude/agents/public-repo-security.md`):
  - before the repository is first created on GitHub and before the first push;
  - before every `git push`, on the commits being pushed and the working tree;
  - before a commit that touches `.github/workflows/`, `infra/`, `deploy/`, `node/`, `drills/`,
    `tools/`, `results/`, `.claude/`, `.gitignore` or this file;
  - after a change to the GitHub repository settings (ruleset, environments, Actions permissions).
- Verdict BLOCK: do not commit or push. Tell the owner every BLOCK finding and propose the fix.
- Verdict WARN: tell the owner the findings and push only after the owner agrees.
- Verdict PASS: go ahead, and say in one line that the check passed.
- If the agent reports that a secret is already on GitHub, the first step is to revoke or rotate
  it. Rewriting history comes after and is the owner's decision.
- `pre-commit` (gitleaks) runs on every commit; install it once with `pre-commit install`.

## AWS access

- Claude reads AWS only with the profile `default` (IAM user `claude-ro`, read-only). Claude never
  uses the admin profile, never reads `~/.aws/credentials`, and never runs `terraform apply`,
  `destroy`, `import` or `state` write commands; `.claude/settings.json` and the user settings
  deny them.
- Claude never uses the operator role `project43-rl-operator` (its profile, `sts assume-role`,
  or `tools/drill.py`, which runs drills through it): drills and evidence are the owner's
  runs. `.claude/settings.json` denies those commands.
- Local `terraform plan` with `claude-ro` runs with `-lock=false` (it cannot write the lock).
- Writes reach AWS through the pipeline (OIDC, environment `infra`, approved by the owner) or
  are run by the owner in their own WSL bash shell with `export AWS_PROFILE=tf-admin`.
- Commands for the owner are bash for WSL with `/mnt/c/...` paths.
- Mask 12-digit account IDs in every output shown or saved.

## Never commit

- AWS access keys, any token or password, private keys.
- Terraform state, plan files, `infra/bootstrap/terraform.tfvars`.
- A kubeconfig or `k3s.yaml`.
- The owner's personal email address. Commits use the GitHub noreply address set in the local git config.
- The AWS account ID or the state bucket's name. Workflows read them only from secrets: the
  repository secrets `PLAN_ROLE_ARN` and `TF_STATE_BUCKET`, and `APPLY_ROLE_ARN` of the
  environment `infra`.
- Unredacted drill evidence: `results/` holds only output that passed redaction (no account ID,
  ARNs with an account, keys, tokens, public IPs, emails, Secret contents).

## Conventions

- `main` is protected by a ruleset. Work on a branch and merge through a pull request.
- Merge with the rebase method only (`gh pr merge --rebase`). After every merge, check the new
  commits' author emails.
- The environment `infra` accepts deployments only from `main`, with the owner as reviewer.
- Repository files are written in English; Claude talks to the owner in Czech.
- AWS access in CI is OIDC only: no AWS credential in GitHub Secrets, no secret name contains `AWS`.
- Text a workflow posts itself (PR comment, job summary, issue) is public and not masked; it goes
  through the redaction step.
- Owner-only steps in PLAN.md (AWS account, bootstrap apply, GitHub settings, approvals) are not
  done by Claude unless the owner asks.
