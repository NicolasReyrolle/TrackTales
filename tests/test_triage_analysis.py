import sys
from importlib import import_module, reload
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / ".github" / "scripts"))
analyze_issue = import_module("triage_agent.analysis").analyze_issue


@pytest.mark.parametrize(
    ("body", "classification"),
    [
        ("Duplicate workouts are shown after import.", "bug"),
        ("Duplicate of #123.", "invalid"),
    ],
)
def test_duplicate_classification_requires_issue_reference(body: str, classification: str) -> None:
    assert analyze_issue("Issue", body).classification == classification


@pytest.mark.parametrize(
    "title",
    [
        "Why does importing keep failing?",
        "Why is the app crashing?",
    ],
)
def test_bug_inflections_take_priority_over_question_wording(title: str) -> None:
    assert analyze_issue(title, "").classification == "bug"


@pytest.mark.parametrize(
    "body",
    [
        "Steps to reproduce: unknown",
        "Expected behavior:",
        "Sample XML",
        "Steps to reproduce: ...",
    ],
)
def test_empty_test_evidence_is_not_testable(body: str) -> None:
    assert not analyze_issue("Issue", body).is_testable


@pytest.mark.parametrize(
    "body",
    [
        "Steps to reproduce: Import the export and open the trends tab.",
        "Expected behavior\nThe app should show the workout.",
        "Attached sample: health-export.xml",
    ],
)
def test_actionable_test_evidence_is_testable(body: str) -> None:
    assert analyze_issue("Issue", body).is_testable


@pytest.mark.parametrize(
    ("title", "body"),
    [
        ("Add heart-rate variability trends from Apple Health exports", "Parse SDNN records."),
        (
            "Parse HeartRateVariabilitySDNN records, preserve units, and add XML test fixture",
            "Keep lxml security options intact.",
        ),
        (
            "Aggregate HRV SDNN trends with unit normalization and minimum-coverage rules",
            "Exclude unsupported units and invalid samples.",
        ),
        (
            "Display contextual HRV (SDNN) trend in Health Data tab",
            "Existing exports without HRV continue to load and render correctly without errors.",
        ),
        ("UI polish", "Extend existing components and implement new features."),
    ],
)
def test_enhancement_wording_classifies_as_enhancement(title: str, body: str) -> None:
    assert analyze_issue(title, body).classification == "enhancement"


@pytest.mark.parametrize(
    ("title", "body"),
    [
        ("Adding a workout crashes the app", "Steps to reproduce: add a new run."),
        ("Parser error when extending GPX loader", "Traceback observed during import."),
    ],
)
def test_bug_in_title_takes_precedence_over_feature_verbs(title: str, body: str) -> None:
    assert analyze_issue(title, body).classification == "bug"


@pytest.mark.parametrize(
    ("title", "body"),
    [
        # Negation word + intervening subject + failure term — must NOT suppress
        ("Parsing without GPS crashes the app", ""),
        ("Loading without a valid file fails silently", ""),
        # Missing workaround phrasing — must NOT suppress
        ("No fallback when the parser fails", ""),
        ("No workaround for the crash", ""),
    ],
)
def test_indirect_negation_does_not_suppress_bug_signal(title: str, body: str) -> None:
    assert analyze_issue(title, body).classification == "bug"


@pytest.mark.parametrize(
    ("title", "body"),
    [
        # Direct negation of the failure term — must suppress
        ("Prevent crashes on startup", "Add a guard to avoid errors."),
        ("Add export feature with no errors", ""),
    ],
)
def test_direct_negation_suppresses_bug_signal(title: str, body: str) -> None:
    assert analyze_issue(title, body).classification != "bug"


def test_how_question_classifies_as_question() -> None:
    assert analyze_issue("How do I export my workouts?", "").classification == "question"


@pytest.mark.parametrize(
    "title",
    [
        "How do I add a workout?",
        "How do I parse GPX files?",
    ],
)
def test_interrogative_feature_verb_classifies_as_question(title: str) -> None:
    assert analyze_issue(title, "").classification == "question"


@pytest.mark.parametrize(
    ("title", "expected_classification", "expected_severity"),
    [
        ("GPX routes are not displayed now", "bug", "medium"),
        ("Heart rate is not parsed after import", "bug", "medium"),
    ],
)
def test_negated_feature_verb_classifies_as_bug(
    title: str, expected_classification: str, expected_severity: str
) -> None:
    result = analyze_issue(title, "")
    assert result.classification == expected_classification
    assert result.severity == expected_severity


def test_existing_classification_label_is_respected_in_analysis() -> None:
    result = analyze_issue(
        "Adjust parser behavior",
        "No matching keywords here.",
        existing_labels=["enhancement"],
    )
    assert result.classification == "enhancement"


def test_existing_label_takes_priority_over_invalid_body_text() -> None:
    result = analyze_issue("Some bug", "Duplicate of #123.", existing_labels=["bug"])
    assert result.classification == "bug"
    assert "**bug**" in result.formatted_comment


def test_agent_does_not_add_conflicting_classification_label(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    issue_mock = MagicMock()
    issue_mock.title = "Adjust parser behavior"
    issue_mock.body = "No matching keywords here."
    issue_mock.labels = [SimpleNamespace(name="enhancement")]

    repo_mock = MagicMock()
    repo_mock.get_issue.return_value = issue_mock
    repo_mock.get_labels.return_value = [
        SimpleNamespace(name="bug"),
        SimpleNamespace(name="enhancement"),
        SimpleNamespace(name="severity:low"),
    ]

    github_instance = MagicMock()
    github_instance.get_repo.return_value = repo_mock
    monkeypatch.setitem(
        sys.modules, "github", SimpleNamespace(Github=MagicMock(return_value=github_instance))
    )

    agent_module = reload(import_module("triage_agent.agent"))
    agent = agent_module.IssueTriageAgent("token", 446, "NicolasReyrolle/TrackTales")
    agent.execute_triage()

    added_labels = set(issue_mock.add_to_labels.call_args.args)
    assert "bug" not in added_labels
    assert "severity:low" in added_labels
    comment = issue_mock.create_comment.call_args.args[0]
    assert "**enhancement**" in comment
