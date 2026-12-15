variable "region" {
  # The account's organization allows only eu-north-1 (a service control policy
  # denies regional calls elsewhere; global services like IAM still work).
  description = "AWS region for the state bucket and all infrastructure."
  type        = string
  default     = "eu-north-1"
}

variable "project" {
  description = "Name prefix for every resource."
  type        = string
  default     = "project43"
}

variable "github_owner" {
  description = "GitHub user or organization that owns the repository."
  type        = string
}

variable "github_repo" {
  description = "Repository name (without owner)."
  type        = string
}

variable "github_owner_id" {
  description = "Numeric ID of the owner: gh api users/<owner> --jq .id"
  type        = number
}

variable "github_repo_id" {
  description = "Numeric ID of the repository: gh api repos/<owner>/<repo> --jq .id"
  type        = number
}

variable "github_environment" {
  description = "GitHub environment whose jobs may assume the apply role."
  type        = string
  default     = "infra"
}

variable "create_oidc_provider" {
  description = "Set to false if the account already has the GitHub OIDC provider."
  type        = bool
  default     = true
}

variable "allowed_instance_types" {
  description = "Instance types the CI apply role may launch."
  type        = list(string)
  default     = ["t3.small"]
}

variable "budget_usd" {
  description = "Monthly cost budget in USD. Alerts at 50 % actual and 100 % forecast."
  type        = number
  default     = 5
}

variable "budget_email" {
  description = "Where budget alerts go. Keep it in a local, gitignored tfvars file."
  type        = string
}
