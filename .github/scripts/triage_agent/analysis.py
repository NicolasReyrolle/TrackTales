import re
from collections.abc import Sequence
from typing import Literal

from .models import TriageAnalysis

Classification = Literal["bug", "enhancement", "question", "invalid"]

CLASSIFICATION_LABELS: frozenset[str] = frozenset({"bug", "enhancement", "question", "invalid"})
_EXISTING_CLASSIFICATION_PRIORITY: tuple[Classification, ...] = (
    "invalid",
    "enhancement",
    "question",
    "bug",
)

_BUG_TERMS = re.compile(
    r"\b(?:bugs?|errors?|crash(?:es|ed|ing)?|fail(?:s|ures?|ed|ing)?|"
    r"incorrect|wrong|regressions?|broken|exceptions?|tracebacks?)\b"
)
_NEGATED_BUG_PHRASES = re.compile(
    r"\b(?:without|no|zero|prevent(?:s|ing)?|avoid(?:s|ing)?)\s+"
    r"(?:any\s+)?"
    r"(?:bugs?|errors?|crash(?:es|ed|ing)?|fail(?:s|ures?|ed|ing)?|regressions?|breaking)\b"
)
_FEATURE_TERMS = re.compile(
    r"\b(?:"
    r"features?|enhancements?|requests?|"
    r"improv(?:e[sd]?|ing|ements?)|"
    r"supports?|supporting|"
    r"add(?:s|ed|ing)?|implement(?:s|ed|ing|ation)?|"
    r"display(?:s|ed|ing)?|expos(?:e[sd]?|ing)|"
    r"extend(?:s|ed|ing)?|introduc(?:e[sd]?|ing)|"
    r"enabl(?:e[sd]?|ing)|provid(?:e[sd]?|ing)|"
    r"pars(?:e[sd]?|ing)|aggregat(?:e[sd]?|ing|ion)|"
    r"integrat(?:e[sd]?|ing|ion)|visualiz(?:e[sd]?|ing)"
    r")\b"
)
_NEGATED_FEATURE_PHRASES = re.compile(
    r"\b(?:not|no longer|never|cannot|can't|won't|doesn't|don't|isn't|aren't)\s+"
    r"(?:[\w-]+\s+){0,2}"
    r"(?:display(?:s|ed|ing)?|expos(?:e[sd]?|ing)|implement(?:s|ed|ing|ation)?"
    r"|support(?:s|ed|ing)?|enabl(?:e[sd]?|ing)|provid(?:e[sd]?|ing)"
    r"|pars(?:e[sd]?|ing)|integrat(?:e[sd]?|ing|ion)|visualiz(?:e[sd]?|ing))\b"
)
_QUESTION_TERMS = re.compile(r"\b(?:how|what|why|question|help)\b")
_INVALID_TERMS = re.compile(r"\b(?:spam|unrelated|duplicate\s+of\s+#\d+|not an issue)\b")
_CRITICAL_TERMS = re.compile(r"\b(?:data loss|corrupt(?:ion|ed)?|security|vulnerability)\b")
_HIGH_TERMS = re.compile(r"\b(?:crash(?:es|ed)?|exception|traceback|unusable|blocking)\b")
_TEST_EVIDENCE_SECTION = re.compile(
    r"^\s*(?:#{1,6}\s*)?(?:steps(?: to reproduce)?|to reproduce|reproduction|"
    r"expected behavior|actual behavior|traceback|sample (?:xml|gpx))\s*:?\s*(.*)$",
    re.IGNORECASE,
)
_TEST_EVIDENCE_FILE = re.compile(r"\b[\w.-]+\.(?:xml|gpx)\b", re.IGNORECASE)
_NON_ACTIONABLE_EVIDENCE = re.compile(
    r"(?:unknown|n/?a|none(?: provided)?|tbd|todo|not provided|not applicable|no steps|no data)"
    r"[.!? ]*",
    re.IGNORECASE,
)


def _is_actionable_evidence(evidence: str) -> bool:
    evidence = evidence.strip(" \t*_`-")
    return (
        bool(evidence)
        and bool(re.search(r"[a-z0-9]", evidence))
        and not bool(_NON_ACTIONABLE_EVIDENCE.fullmatch(evidence))
    )


def _section_evidence(lines: list[str], index: int, inline: str) -> str:
    if inline:
        return inline
    for next_line in lines[index + 1 :]:
        if not next_line.strip():
            continue
        if _TEST_EVIDENCE_SECTION.match(next_line):
            break
        return next_line.strip()
    return ""


def _has_test_evidence(text: str) -> bool:
    if _TEST_EVIDENCE_FILE.search(text):
        return True
    lines = text.splitlines()
    for index, line in enumerate(lines):
        match = _TEST_EVIDENCE_SECTION.match(line)
        if match and _is_actionable_evidence(
            _section_evidence(lines, index, match.group(1).strip())
        ):
            return True
    return False


def _has_bug_signal(text: str) -> bool:
    cleaned = _NEGATED_BUG_PHRASES.sub(" ", text)
    return bool(_BUG_TERMS.search(cleaned))


def _existing_classification(existing_labels: Sequence[str] | None) -> Classification | None:
    if not existing_labels:
        return None
    normalized = {label.strip().lower() for label in existing_labels}
    for label in _EXISTING_CLASSIFICATION_PRIORITY:
        if label in normalized:
            return label
    return None


def _classify_issue(
    title_text: str,
    full_text: str,
    existing_labels: Sequence[str] | None,
) -> Classification:
    if (existing := _existing_classification(existing_labels)) is not None:
        return existing
    if _INVALID_TERMS.search(full_text):
        return "invalid"
    if _has_bug_signal(title_text):
        return "bug"
    if _QUESTION_TERMS.search(title_text):
        return "question"
    cleaned_title = _NEGATED_FEATURE_PHRASES.sub(" ", title_text)
    if _FEATURE_TERMS.search(cleaned_title):
        return "enhancement"
    if _has_bug_signal(full_text):
        return "bug"
    if _QUESTION_TERMS.search(full_text):
        return "question"
    cleaned_full = _NEGATED_FEATURE_PHRASES.sub(" ", full_text)
    if _FEATURE_TERMS.search(cleaned_full):
        return "enhancement"
    return "bug"


def analyze_issue(
    title: str,
    body: str,
    existing_labels: Sequence[str] | None = None,
) -> TriageAnalysis:
    title_text = title.lower()
    text = f"{title}\n{body}".lower()
    classification = _classify_issue(title_text, text, existing_labels)

    severity: Literal["low", "medium", "high", "critical"]
    if _CRITICAL_TERMS.search(text):
        severity = "critical"
    elif _HIGH_TERMS.search(text):
        severity = "high"
    elif classification != "bug":
        severity = "low"
    else:
        severity = "medium"

    summary = title.strip() or "Issue submitted without a title"
    return TriageAnalysis(
        classification=classification,
        severity=severity,
        is_testable=_has_test_evidence(text),
        summary=summary,
        suggested_labels=[],
        formatted_comment=(
            f"Automated triage classified this as **{classification}** "
            f"with **{severity}** severity.\n\n**Summary:** {summary}"
        ),
    )
