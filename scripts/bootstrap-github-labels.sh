#!/usr/bin/env bash
set -euo pipefail

REPO="${1:-$(gh repo view --json nameWithOwner -q .nameWithOwner)}"

if ! command -v gh >/dev/null 2>&1; then
  echo "gh CLI is required" >&2
  exit 1
fi

upsert_label() {
  local name="$1" description="$2" color="$3"
  if gh label list --repo "$REPO" --limit 200 --json name --jq '.[].name' | grep -Fxq "$name"; then
    gh label edit "$name" --repo "$REPO" --description "$description" --color "$color" >/dev/null
    echo "updated  $name"
  else
    gh label create "$name" --repo "$REPO" --description "$description" --color "$color" >/dev/null
    echo "created  $name"
  fi
}

# Categories not supplied by GitHub's default label set.
upsert_label "ex improve" "UX/UI polish, performance, accessibility, or usability improvement" "1d76db"
upsert_label "new feature" "Net-new user-facing capability (owner approval required)" "0e8a16"
upsert_label "ops" "Deployment, infrastructure, and operations work" "5319e7"

# Areas.
upsert_label "area:frontend" "Frontend application work" "1d76db"
upsert_label "area:backend" "Backend service and middleware work" "0e8a16"
upsert_label "area:ops" "Aliyun operations and runtime configuration" "fbca04"
upsert_label "area:shared" "Cross-cutting work that needs sequencing" "bfd4f2"
upsert_label "area:docs" "Docs, bot souls, templates, and repository tooling" "0075ca"

# Workflow states.
upsert_label "backlog" "Created by the PO, awaiting dispatch" "ededed"
upsert_label "ready-for-dev" "Scoped, contracted, and assigned by the PO" "006b75"
upsert_label "in-progress" "Being implemented by the assignee" "5319e7"
upsert_label "in-review" "PR open and under adversarial review" "c5def5"
upsert_label "ready-for-qa" "Merged to main; awaiting deployment and PO acceptance" "0052cc"
upsert_label "blocked" "Unresolved dependency, decision, credential, or review impasse" "e99695"
