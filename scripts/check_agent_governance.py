"""Static health checks for agent instructions and repository knowledge.

This script never opens known secret files and never prints candidate secret values.
It uses only the Python standard library so it can run before project dependencies are installed.
"""

from __future__ import annotations

import json
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
ALLOWED_KNOWLEDGE_STATUS = {"draft", "review", "active", "superseded", "archived"}
REQUIRED_KNOWLEDGE_FIELDS = {
    "title",
    "kind",
    "status",
    "tags",
    "owner",
    "updated_at",
    "source_files",
    "canonical_source",
    "source_of_truth",
}
EXPECTED_AGENTS = {
    "nanami-products-ai-chief.toml": ("nanami_products_ai_chief", "read-only"),
    "nanami-products-code-researcher.toml": ("nanami_products_code_researcher", "read-only"),
    "nanami-products-implementation-operator.toml": (
        "nanami_products_implementation_operator",
        "workspace-write",
    ),
    "nanami-products-knowledge-curator.toml": (
        "nanami_products_knowledge_curator",
        "read-only",
    ),
    "nanami-products-quality-auditor.toml": (
        "nanami_products_quality_auditor",
        "read-only",
    ),
}
REQUIRED_SHARED_DENY = {
    "Read(./.env)",
    "Read(./.env.*)",
    "Read(./deploy.env.yaml)",
    "Bash(gcloud run *)",
    "Bash(gcloud auth *)",
    "Bash(git rm *)",
}
RISKY_ALLOW_FRAGMENTS = (
    "gcloud run ",
    "gcloud auth ",
    "git rm ",
    "pip install *",
    "read(//c/users/haser/dev/**)",
)
SECRET_ASSIGNMENT_RE = re.compile(
    r"""(?ix)
    \b(?:api[_-]?key|access[_-]?token|auth[_-]?token|sync[_-]?token|
    secret|password|credential)\b
    \s*[:=]\s*["']?
    ([A-Za-z0-9_+./=-]{20,})
    """
)
KNOWN_SECRET_PREFIX_RE = re.compile(
    r"(?i)\b(?:sk-[A-Za-z0-9_-]{20,}|ghp_[A-Za-z0-9]{20,}|AIza[A-Za-z0-9_-]{20,})\b"
)
MARKDOWN_LINK_RE = re.compile(r"(?<!!)\[[^\]]+\]\(([^)]+)\)")


@dataclass(frozen=True)
class Finding:
    level: str
    path: str
    line: int
    code: str
    message: str


def parse_frontmatter(text: str) -> tuple[dict[str, str], int] | None:
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return None
    try:
        end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    except StopIteration:
        return None

    values: dict[str, str] = {}
    for raw in lines[1:end]:
        if ":" not in raw or raw.lstrip().startswith("#"):
            continue
        key, value = raw.split(":", 1)
        values[key.strip()] = value.strip()
    return values, end + 1


def is_placeholder(value: str) -> bool:
    lower = value.lower()
    markers = (
        "example",
        "placeholder",
        "changeme",
        "dummy",
        "sample",
        "test",
        "your_",
        "xxxxx",
    )
    if any(marker in lower for marker in markers):
        return True
    compact = re.sub(r"[^A-Za-z0-9]", "", value)
    return len(set(compact.lower())) < 6


def secret_line_number(text: str) -> int | None:
    for regex in (SECRET_ASSIGNMENT_RE, KNOWN_SECRET_PREFIX_RE):
        for match in regex.finditer(text):
            value = match.group(1) if match.lastindex else match.group(0)
            if not is_placeholder(value):
                return text.count("\n", 0, match.start()) + 1
    return None


def tracked_files() -> list[Path]:
    result = subprocess.run(
        ["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"],
        cwd=ROOT,
        check=True,
        capture_output=True,
    )
    return [
        ROOT / item.decode("utf-8", errors="surrogateescape")
        for item in result.stdout.split(b"\0")
        if item
    ]


def relative(path: Path) -> str:
    return path.relative_to(ROOT).as_posix()


def check_agent_files(findings: list[Finding]) -> None:
    agents_dir = ROOT / ".codex" / "agents"
    actual = {path.name for path in agents_dir.glob("*.toml")}
    for missing in sorted(set(EXPECTED_AGENTS) - actual):
        findings.append(Finding("ERROR", ".codex/agents", 1, "AGENT_MISSING", missing))
    for unexpected in sorted(actual - set(EXPECTED_AGENTS)):
        findings.append(
            Finding("WARNING", f".codex/agents/{unexpected}", 1, "AGENT_UNEXPECTED", "未登録のagent定義")
        )

    names: set[str] = set()
    writers = 0
    for filename, (expected_name, expected_mode) in EXPECTED_AGENTS.items():
        path = agents_dir / filename
        if not path.exists():
            continue
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except (OSError, tomllib.TOMLDecodeError) as exc:
            findings.append(Finding("ERROR", relative(path), 1, "TOML_INVALID", str(exc)))
            continue

        name = data.get("name")
        mode = data.get("sandbox_mode")
        prompt = data.get("developer_instructions", "")
        if name != expected_name:
            findings.append(Finding("ERROR", relative(path), 1, "AGENT_NAME", "nameが期待値と不一致"))
        if name in names:
            findings.append(Finding("ERROR", relative(path), 1, "AGENT_DUPLICATE", "nameが重複"))
        names.add(str(name))
        if mode != expected_mode:
            findings.append(Finding("ERROR", relative(path), 1, "AGENT_MODE", "sandbox_modeが期待値と不一致"))
        if mode == "workspace-write":
            writers += 1
        if "AGENTS.md" not in prompt:
            findings.append(Finding("ERROR", relative(path), 1, "AGENT_ROOT_RULE", "AGENTS.md参照がない"))

    if writers != 1:
        findings.append(
            Finding("ERROR", ".codex/agents", 1, "WRITER_COUNT", f"workspace-write agent数={writers}")
        )


def check_claude_permissions(findings: list[Finding]) -> None:
    shared = ROOT / ".claude" / "settings.json"
    paths = [shared, ROOT / ".claude" / "settings.local.json"]
    documents: dict[Path, dict] = {}
    for path in paths:
        if not path.exists():
            if path == shared:
                findings.append(Finding("ERROR", relative(path), 1, "SETTINGS_MISSING", "共有設定がない"))
            continue
        try:
            documents[path] = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            findings.append(Finding("ERROR", relative(path), 1, "JSON_INVALID", str(exc)))

    shared_permissions = documents.get(shared, {}).get("permissions", {})
    shared_deny = set(shared_permissions.get("deny", []))
    for rule in sorted(REQUIRED_SHARED_DENY - shared_deny):
        findings.append(Finding("ERROR", relative(shared), 1, "DENY_MISSING", rule))

    for path, data in documents.items():
        allow = data.get("permissions", {}).get("allow", [])
        for rule in allow:
            normalized = str(rule).lower()
            if any(fragment in normalized for fragment in RISKY_ALLOW_FRAGMENTS):
                findings.append(
                    Finding("ERROR", relative(path), 1, "RISKY_ALLOW", "包括的な危険権限がallowに存在")
                )


def check_knowledge(findings: list[Finding]) -> None:
    knowledge = ROOT / "knowledge"
    for path in sorted(knowledge.rglob("*.md")):
        text = path.read_text(encoding="utf-8")
        parsed = parse_frontmatter(text)
        if parsed is None:
            findings.append(Finding("ERROR", relative(path), 1, "FRONTMATTER", "frontmatterがないか未閉鎖"))
            continue
        fields, body_start = parsed
        for key in sorted(REQUIRED_KNOWLEDGE_FIELDS - set(fields)):
            findings.append(Finding("ERROR", relative(path), 1, "FIELD_MISSING", key))
        status = fields.get("status")
        if status and status not in ALLOWED_KNOWLEDGE_STATUS:
            findings.append(Finding("ERROR", relative(path), 1, "STATUS_INVALID", status))
        if status == "active" and fields.get("source_of_truth") == "true" and not fields.get("canonical_scope"):
            findings.append(
                Finding("ERROR", relative(path), 1, "CANONICAL_SCOPE", "activeな正本にcanonical_scopeがない")
            )

        for line_no, line in enumerate(text.splitlines()[body_start:], start=body_start + 1):
            for match in MARKDOWN_LINK_RE.finditer(line):
                raw_target = match.group(1).strip().strip("<>")
                target = unquote(raw_target.split("#", 1)[0].strip())
                if not target or "://" in target or target.startswith(("mailto:", "obsidian:")):
                    continue
                if " " in target and not raw_target.startswith("<"):
                    target = target.split(" ", 1)[0]
                resolved = (path.parent / target).resolve()
                try:
                    resolved.relative_to(ROOT.resolve())
                except ValueError:
                    findings.append(
                        Finding("ERROR", relative(path), line_no, "LINK_OUTSIDE", "repository外へのlocal link")
                    )
                    continue
                if not resolved.exists():
                    findings.append(
                        Finding("ERROR", relative(path), line_no, "LINK_BROKEN", target)
                    )


def check_instruction_consistency(findings: list[Finding]) -> None:
    agents = ROOT / "AGENTS.md"
    if agents.stat().st_size > 32768:
        findings.append(Finding("ERROR", "AGENTS.md", 1, "AGENTS_SIZE", "32 KiBを超過"))

    forbidden_phrases = (
        "stores results in SQLite",
        "saved to SQLite via",
        "init_db() はアプリ起動時",
    )
    for name in ("AGENTS.md", "CLAUDE.md"):
        path = ROOT / name
        text = path.read_text(encoding="utf-8")
        for phrase in forbidden_phrases:
            if phrase in text:
                line = text.count("\n", 0, text.index(phrase)) + 1
                findings.append(Finding("ERROR", name, line, "STALE_ARCHITECTURE", phrase))

    for name in (
        "docs/CODEX_TASK_western_w0_sync.md",
        "docs/CODEX_TASK_yaml_v2_time_provisional.md",
    ):
        text = (ROOT / name).read_text(encoding="utf-8")[:800]
        if "status: completed" not in text or "do_not_execute: true" not in text:
            findings.append(Finding("ERROR", name, 1, "HISTORICAL_TASK", "完了・実行禁止markerがない"))

    report = (ROOT / "report.md").read_text(encoding="utf-8")
    if "status: superseded" not in report[:500]:
        findings.append(Finding("ERROR", "report.md", 1, "REPORT_STATUS", "superseded markerがない"))


def check_tracked_secrets(findings: list[Finding]) -> None:
    skipped_names = {
        ".env",
        "deploy.env.yaml",
    }
    text_suffixes = {".md", ".txt", ".toml", ".json", ".yaml", ".yml", ".py", ".ps1", ".sh"}
    try:
        paths = tracked_files()
    except (OSError, subprocess.CalledProcessError) as exc:
        findings.append(Finding("ERROR", ".", 1, "GIT_FILES", str(exc)))
        return

    for path in paths:
        if path.name in skipped_names or path.suffix.lower() not in text_suffixes or not path.is_file():
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        line = secret_line_number(text)
        if line is not None:
            findings.append(
                Finding(
                    "ERROR",
                    relative(path),
                    line,
                    "POSSIBLE_SECRET",
                    "秘密らしき値を検出（値は非表示）",
                )
            )


def run_checks() -> list[Finding]:
    findings: list[Finding] = []
    check_agent_files(findings)
    check_claude_permissions(findings)
    check_knowledge(findings)
    check_instruction_consistency(findings)
    check_tracked_secrets(findings)
    return findings


def main() -> int:
    findings = run_checks()
    for finding in findings:
        print(
            f"{finding.level} {finding.path}:{finding.line} "
            f"[{finding.code}] {finding.message}"
        )
    errors = sum(finding.level == "ERROR" for finding in findings)
    warnings = sum(finding.level == "WARNING" for finding in findings)
    if errors:
        print(f"FAIL: {errors} error(s), {warnings} warning(s)")
        return 1
    print(f"PASS: agent governance checks ({warnings} warning(s))")
    return 0


if __name__ == "__main__":
    sys.exit(main())
