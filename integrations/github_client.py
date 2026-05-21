"""GitHub PR creation for approved patches.

Given an approved Patch we:
  1. Create a branch off ``GITHUB_BASE_BRANCH`` (default ``main``).
  2. Update / create the patched file at ``patch.target_path``.
  3. Open a PR back to base with a structured body summarising the incident.

The branch name is ``dra/<incident-id-prefix>-<model-name>``.

If GITHUB_TOKEN / GITHUB_REPO are unset we return a "dry run" payload so the
demo and tests still pass.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from typing import Optional

from core.models import BlastRadius, Incident, Patch, Triage


@dataclass
class PRResult:
    ok: bool
    dry_run: bool
    url: Optional[str]
    number: Optional[int]
    branch: Optional[str]
    error: Optional[str] = None

    def to_dict(self) -> dict:
        return {
            "ok": self.ok,
            "dry_run": self.dry_run,
            "url": self.url,
            "number": self.number,
            "branch": self.branch,
            "error": self.error,
        }


def _branch_name(incident: Incident) -> str:
    prefix = incident.id[:8]
    safe = "".join(c if c.isalnum() else "-" for c in incident.model_name)
    return f"dra/{prefix}-{safe}"[:80]


def _build_body(
    incident: Incident,
    triage: Optional[Triage],
    blast: Optional[BlastRadius],
    patch: Patch,
) -> str:
    cat = triage.category.value if triage else "unclassified"
    confidence = f"{triage.confidence:.0%}" if triage else "n/a"
    severity = blast.severity if blast else "unknown"

    return f"""## dbt Reliability Agent — automated patch

This PR was opened by the dbt Reliability Agent after human approval.

### Incident
- **ID:** `{incident.id}`
- **Model:** `{incident.model_name}` ({incident.resource_type})
- **Project:** `{incident.dbt_project or '—'}`
- **dbt run id:** `{incident.dbt_run_id or '—'}`

### Triage
- **Category:** `{cat}`
- **Confidence:** {confidence}
- **Mode:** {triage.mode if triage else '—'}
- **Root cause:** {triage.root_cause if triage else 'n/a'}

### Blast radius (severity: `{severity}`)
- Downstream models: {len(blast.downstream_models) if blast else 0}
- Impacted exposures: {len(blast.impacted_exposures) if blast else 0}
- Impacted metrics: {len(blast.impacted_metrics) if blast else 0}

### Patch
- **File:** `{patch.target_path}`
- **Description:** {patch.description}
- **Safety status:** `{patch.status.value}`

### Failure message
```
{(incident.failure_message or '').strip()[:2000]}
```

---

*Audit trail and full context: open the incident in the DRA dashboard.*
"""


def open_pr(
    incident: Incident,
    triage: Optional[Triage],
    blast: Optional[BlastRadius],
    patch: Patch,
) -> PRResult:
    token = os.getenv("GITHUB_TOKEN")
    repo_full = os.getenv("GITHUB_REPO")
    base = os.getenv("GITHUB_BASE_BRANCH", "main")
    branch = _branch_name(incident)
    body = _build_body(incident, triage, blast, patch)

    if not token or not repo_full:
        return PRResult(
            ok=True,
            dry_run=True,
            url=None,
            number=None,
            branch=branch,
            error=None,
        )

    try:
        from github import Github, InputGitAuthor  # type: ignore

        gh = Github(token)
        repo = gh.get_repo(repo_full)

        base_ref = repo.get_branch(base)
        try:
            repo.get_branch(branch)
        except Exception:
            repo.create_git_ref(ref=f"refs/heads/{branch}", sha=base_ref.commit.sha)

        author = InputGitAuthor("dbt-reliability-agent", "dra@noreply.local")
        commit_message = f"DRA: {patch.description}"

        try:
            existing = repo.get_contents(patch.target_path, ref=branch)
            repo.update_file(
                path=patch.target_path,
                message=commit_message,
                content=patch.proposed_sql,
                sha=existing.sha,
                branch=branch,
                author=author,
                committer=author,
            )
        except Exception:
            repo.create_file(
                path=patch.target_path,
                message=commit_message,
                content=patch.proposed_sql,
                branch=branch,
                author=author,
                committer=author,
            )

        pr = repo.create_pull(
            title=f"DRA: fix {incident.model_name} ({(triage.category.value if triage else 'unknown')})",
            body=body,
            base=base,
            head=branch,
        )
        return PRResult(
            ok=True,
            dry_run=False,
            url=pr.html_url,
            number=pr.number,
            branch=branch,
        )
    except Exception as exc:
        return PRResult(ok=False, dry_run=False, url=None, number=None, branch=branch, error=str(exc)[:500])
