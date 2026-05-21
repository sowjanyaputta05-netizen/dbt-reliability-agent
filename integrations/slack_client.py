"""Slack integration.

We send a rich Block Kit message per incident with:
  * Root cause + confidence
  * Blast radius summary
  * Patch description + diff preview
  * Approve / Reject buttons (the action ``value`` carries incident+patch IDs)
  * A link back to the dashboard

``post_incident`` is a no-op if SLACK_BOT_TOKEN is unset, so the demo runs
without any real Slack credentials.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import time
from typing import Optional

from core.models import Incident, Patch, Triage
from core.models import BlastRadius


def _truncate(text: str, limit: int = 2800) -> str:
    if not text:
        return ""
    return text if len(text) <= limit else text[: limit - 3] + "..."


def build_incident_blocks(
    incident: Incident,
    triage: Optional[Triage],
    blast: Optional[BlastRadius],
    patches: list[Patch],
    *,
    dashboard_base_url: Optional[str] = None,
) -> list[dict]:
    dashboard_base_url = dashboard_base_url or os.getenv(
        "DASHBOARD_BASE_URL", "http://localhost:8000"
    )

    header = (
        f":rotating_light: dbt incident: *{incident.model_name}* "
        f"({incident.resource_type})"
    )
    severity = (blast.severity if blast else "unknown").upper()

    cat = triage.category.value if triage else "unclassified"
    confidence = f"{triage.confidence:.0%}" if triage else "n/a"

    blocks: list[dict] = [
        {"type": "header", "text": {"type": "plain_text", "text": header}},
        {
            "type": "section",
            "fields": [
                {"type": "mrkdwn", "text": f"*Project*\n{incident.dbt_project or '—'}"},
                {"type": "mrkdwn", "text": f"*Run id*\n{incident.dbt_run_id or '—'}"},
                {"type": "mrkdwn", "text": f"*Category*\n`{cat}`"},
                {"type": "mrkdwn", "text": f"*Confidence*\n{confidence}"},
                {"type": "mrkdwn", "text": f"*Severity*\n{severity}"},
                {"type": "mrkdwn", "text": f"*Mode*\n{triage.mode if triage else '—'}"},
            ],
        },
        {
            "type": "section",
            "text": {
                "type": "mrkdwn",
                "text": (
                    f"*Root cause*\n{_truncate(triage.root_cause if triage else 'pending')}\n\n"
                    f"*Failure message*\n```{_truncate(incident.failure_message, 1200)}```"
                ),
            },
        },
    ]

    if blast:
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*Blast radius*\n"
                        f"• {len(blast.downstream_models)} downstream models\n"
                        f"• {len(blast.impacted_exposures)} exposures\n"
                        f"• {len(blast.impacted_metrics)} metrics\n"
                        f"• depth {blast.depth}"
                    ),
                },
            }
        )

    for patch in patches[:2]:  # don't spam slack with diffs
        diff_preview = _truncate(patch.diff or "(no diff available)", 1500)
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": (
                        f"*Proposed patch* — `{patch.target_path}`\n"
                        f"{patch.description}\n"
                        f"Safety: `{patch.status.value}`"
                    ),
                },
            }
        )
        blocks.append(
            {
                "type": "section",
                "text": {
                    "type": "mrkdwn",
                    "text": f"```{diff_preview}```",
                },
            }
        )

    if patches:
        first = patches[0]
        value = f"{incident.id}:{first.id}"
        blocks.append(
            {
                "type": "actions",
                "elements": [
                    {
                        "type": "button",
                        "style": "primary",
                        "text": {"type": "plain_text", "text": "Approve"},
                        "action_id": "dra_approve",
                        "value": value,
                    },
                    {
                        "type": "button",
                        "style": "danger",
                        "text": {"type": "plain_text", "text": "Reject"},
                        "action_id": "dra_reject",
                        "value": value,
                    },
                    {
                        "type": "button",
                        "text": {"type": "plain_text", "text": "Open in dashboard"},
                        "url": f"{dashboard_base_url.rstrip('/')}/dashboard#incident={incident.id}",
                        "action_id": "dra_open",
                    },
                ],
            }
        )
    return blocks


def post_incident(
    incident: Incident,
    triage: Optional[Triage],
    blast: Optional[BlastRadius],
    patches: list[Patch],
) -> Optional[dict]:
    """Post the incident to Slack. Returns the Slack API response, or None
    if Slack is not configured."""
    token = os.getenv("SLACK_BOT_TOKEN")
    channel = os.getenv("SLACK_CHANNEL_ID")
    if not token or not channel:
        return None

    try:
        from slack_sdk import WebClient  # type: ignore

        client = WebClient(token=token)
        blocks = build_incident_blocks(incident, triage, blast, patches)
        resp = client.chat_postMessage(
            channel=channel,
            text=f"dbt incident: {incident.model_name}",
            blocks=blocks,
        )
        return resp.data if hasattr(resp, "data") else dict(resp)
    except Exception as exc:
        return {"ok": False, "error": str(exc)[:300]}


# ----------------------- Signature verification ----------------------- #


def verify_slack_signature(
    signing_secret: Optional[str],
    timestamp: str,
    body: bytes,
    signature: str,
    *,
    tolerance_seconds: int = 60 * 5,
) -> bool:
    """Verify the X-Slack-Signature header per Slack's docs."""
    if not signing_secret:
        return False
    try:
        if abs(time.time() - int(timestamp)) > tolerance_seconds:
            return False
    except (TypeError, ValueError):
        return False
    sig_basestring = f"v0:{timestamp}:".encode() + body
    digest = hmac.new(
        signing_secret.encode(), sig_basestring, hashlib.sha256
    ).hexdigest()
    expected = f"v0={digest}"
    return hmac.compare_digest(expected, signature or "")
