"""The end-to-end use cases: investigate an incident, and record a review decision (with emails)."""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from .agent import IncidentAgent, IncidentContext, Investigation
from .git_tools import GitRepository
from .llm import LLMClient, create_llm
from .notify import EmailNotifier
from .report import APPROVED, record_review, report_title, write_report
from .services import ServiceConfig
from .settings import Settings
from .skills import SkillRegistry

log = logging.getLogger(__name__)


@dataclass
class InvestigationOutcome:
    folder: Path
    investigation: Investigation
    error_groups: list[dict[str, Any]]
    emailed: bool


class IncidentPilot:
    def __init__(self, settings: Settings, llm: LLMClient | None = None, skills: SkillRegistry | None = None,
                 notifier: EmailNotifier | None = None):
        self.settings = settings
        self.skills = skills or SkillRegistry(settings.skills_dir, settings.skill_timeout_s)
        self._llm = llm
        self.notifier = notifier or EmailNotifier(settings.smtp)

    @property
    def llm(self) -> LLMClient:  # created on first use, so review commands need no API key
        if self._llm is None:
            self._llm = create_llm(self.settings)
        return self._llm

    def investigate(self, service: ServiceConfig, log_file: Path, title: str, window_start: datetime | None = None,
                    window_end: datetime | None = None, use_database: bool = True,
                    send_email: bool = True) -> InvestigationOutcome:
        s = self.settings
        if not log_file.is_file():
            raise FileNotFoundError(f"log file not found: {log_file}")
        repo = GitRepository.open(service.repo, s.repo_cache_dir, max_commits=s.max_commits,
                                  max_diff_chars=s.max_diff_chars)
        database = service.database if use_database else None
        context = IncidentContext(title=title, service=service.name, log_file=log_file, repo=repo,
                                  window_start=window_start, window_end=window_end, database=database,
                                  database_uri=database.uri() if database else None)

        error_groups = self.error_groups(context)
        log.info("log analyzer: %d error group(s)", len(error_groups))
        agent = IncidentAgent(self.llm, self.skills, s.max_tool_calls, s.lookback_days)
        investigation = agent.investigate(context)
        folder = write_report(context, investigation, error_groups, s.reports_dir)
        log.info("draft report written to %s", folder)

        emailed = False
        if send_email:
            rca = investigation.rca
            body = (f"IncidentPilot drafted a root cause analysis for review.\n\nIncident: {title}\n"
                    f"Service: {service.name}\nConfidence: {rca.confidence:.0%}\n\nSummary: {rca.summary}\n\n"
                    f"Root cause: {rca.root_cause}\n\nThe full report is attached. To decide, run:\n"
                    f"  incidentpilot approve {folder.as_posix()} --by <name>\n"
                    f"  incidentpilot reject {folder.as_posix()} --by <name> --reason <why>\n")
            emailed = self.notifier.send(s.smtp.reviewers, f"[RCA draft] {title}", body, [folder / "report.md"])
        return InvestigationOutcome(folder, investigation, error_groups, emailed)

    def error_groups(self, context: IncidentContext) -> list[dict[str, Any]]:
        """Run the log-analyzer skill directly (no LLM) for the report's error table."""
        run = self.skills.run("log-analyzer", "analyze_logs.py", ["analyze"], context.skill_env())
        if not run.ok:
            log.warning("log analyzer failed: %s", run.stderr.strip()[:300])
            return []
        return json.loads(run.stdout).get("error_groups", [])

    def review(self, folder: Path, approved: bool, reviewer: str, notes: str = "", send_email: bool = True) -> str:
        status = record_review(folder, approved, reviewer, notes)
        if send_email:
            title, smtp = report_title(folder), self.settings.smtp
            if status == APPROVED:
                body = f"{reviewer} approved the RCA for \"{title}\".\n\n{notes}\n\nThe report is attached.".strip()
                self.notifier.send(smtp.team or smtp.reviewers, f"[RCA approved] {title}", body,
                                   [folder / "report.md"])
            else:
                self.notifier.send(smtp.reviewers, f"[RCA rejected] {title}",
                                   f"{reviewer} rejected the RCA for \"{title}\".\n\nReason: {notes}")
        return status
