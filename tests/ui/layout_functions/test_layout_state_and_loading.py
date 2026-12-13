"""Focused tests for ui.layout state/scheduling/loading branches."""

from __future__ import annotations

import asyncio
import contextlib
from datetime import datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

from app_state import state
from ui import layout, summary_tab

from ._helpers import (
    DummyComponent,
    DummyContext,
    DummyTab,
    DummyTabs,
)


class _FakeTask:
    """Minimal task-like object supporting done callbacks."""

    def __init__(self) -> None:
        self.callbacks: list[Any] = []

    def add_done_callback(self, callback: Any) -> None:
        """Add a callback to be called when the task is done."""
        self.callbacks.append(callback)


def test_schedule_best_segments_load_sets_and_clears_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """Scheduling best segments should keep a task ref and clear it on completion."""
    monkeypatch.setattr(state, "best_segments_task", state.best_segments_task)
    fake_task = _FakeTask()

    def _fake_create_task(coro: Any) -> _FakeTask:
        coro.close()
        return fake_task

    with patch("ui.layout.asyncio.create_task", side_effect=_fake_create_task):
        layout.schedule_best_segments_load(force=True)

    assert state.best_segments_task is fake_task
    assert len(fake_task.callbacks) == 1

    fake_task.callbacks[0](fake_task)
    assert state.best_segments_task is None


def test_schedule_health_data_load_sets_and_clears_task(monkeypatch: pytest.MonkeyPatch) -> None:
    """Scheduling health data should keep a task ref and clear it on completion."""
    monkeypatch.setattr(state, "health_data_task", state.health_data_task)
    fake_task = _FakeTask()

    def _fake_create_task(coro: Any) -> _FakeTask:
        coro.close()
        return fake_task

    with patch("ui.layout.asyncio.create_task", side_effect=_fake_create_task):
        layout.schedule_health_data_load(force=True)

    assert state.health_data_task is fake_task
    assert len(fake_task.callbacks) == 1

    fake_task.callbacks[0](fake_task)
    assert state.health_data_task is None


def test_schedule_selected_tab_refresh_sets_and_clears_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scheduling tab refresh should keep a task ref and clear it on completion."""
    monkeypatch.setattr(state, "tab_refresh_task", state.tab_refresh_task)
    fake_task = _FakeTask()

    def _fake_create_task(coro: Any) -> _FakeTask:
        coro.close()
        return fake_task

    with patch("ui.layout.asyncio.create_task", side_effect=_fake_create_task):
        layout.schedule_selected_tab_refresh("running")

    assert state.tab_refresh_task is fake_task
    assert len(fake_task.callbacks) == 1

    fake_task.callbacks[0](fake_task)
    assert state.tab_refresh_task is None


@pytest.mark.asyncio
async def test_schedule_selected_tab_refresh_cancels_previous_task(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Scheduling a new tab refresh should cancel any previous pending refresh task."""
    previous_task = asyncio.create_task(asyncio.sleep(60))
    fake_task = _FakeTask()

    def _fake_create_task(coro: Any) -> _FakeTask:
        coro.close()
        return fake_task

    monkeypatch.setattr(state, "tab_refresh_task", previous_task)
    with patch("ui.layout.asyncio.create_task", side_effect=_fake_create_task):
        layout.schedule_selected_tab_refresh("health_data")
    with contextlib.suppress(asyncio.CancelledError):
        await previous_task
    assert previous_task.cancelled() is True
    assert state.tab_refresh_task is fake_task


def test_build_health_data_graphs_handles_empty_cp_evolution(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Health graph builders should emit correct data; CP/W' empty when evolution frame is empty."""
    records_mock = MagicMock()
    records_mock.resting_heart_rate_stats.return_value = pd.DataFrame(
        {"period": [pd.Period("2025-01", freq="M")], "avg": [60.0]}
    )
    records_mock.weight_stats.return_value = pd.DataFrame(
        {"period": [pd.Period("2025-01", freq="M")], "avg": [70.5]}
    )
    records_mock.vo2_max_stats.return_value = pd.DataFrame(
        {"period": [pd.Period("2025-01", freq="M")], "avg": [50.1]}
    )
    records_mock.get.return_value = pd.DataFrame()

    workouts_mock = MagicMock()
    workouts_mock.get_critical_power_evolution.return_value = pd.DataFrame(
        columns=["period", "critical_power_w", "w_prime_kj"]
    )

    monkeypatch.setattr(state, "records_by_type", records_mock)
    monkeypatch.setattr(state, "workouts", workouts_mock)

    fast_graphs = layout._build_fast_health_graphs()
    assert fast_graphs["heart_rate"] == {"2025-01": 60.0}
    assert fast_graphs["body_mass"] == {"2025-01": 70.5}
    assert fast_graphs["vo2_max"] == {"2025-01": 50.1}

    cp_graphs = layout._build_cp_graphs()
    assert not cp_graphs["critical_power"]
    assert not cp_graphs["w_prime"]


@pytest.mark.asyncio
async def test_load_health_data_success_and_exception_paths(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """load_health_data should set flags on success and recover cleanly on exception."""
    monkeypatch.setattr(state, "health_data_loading", False)
    monkeypatch.setattr(state, "health_data_loaded", False)
    monkeypatch.setattr(state, "health_data_cp_loading", state.health_data_cp_loading)
    monkeypatch.setattr(state, "file_loaded", True)
    monkeypatch.setattr(state, "health_data_graphs", {})
    monkeypatch.setattr(state, "selected_main_tab", "running")

    with (
        patch("ui.layout.render_health_data_tab.refresh") as refresh_mock,
        patch("ui.layout.render_running_health_graphs.refresh") as running_refresh_mock,
        patch("ui.layout.asyncio.to_thread", new=AsyncMock(return_value={"heart_rate": {}})),
    ):
        await layout.load_health_data(force=True)

    assert state.health_data_loaded is True
    assert state.health_data_loading is False
    assert refresh_mock.call_count == 3
    assert running_refresh_mock.call_count == 3

    monkeypatch.setattr(state, "health_data_loaded", False)
    with (
        patch("ui.layout.render_health_data_tab.refresh") as refresh_mock,
        patch("ui.layout.render_running_health_graphs.refresh") as running_refresh_mock,
        patch("ui.layout._logger.exception") as exception_mock,
        patch(
            "ui.layout.asyncio.to_thread",
            new=AsyncMock(side_effect=RuntimeError("boom")),
        ),
    ):
        await layout.load_health_data(force=True)

    exception_mock.assert_called_once()
    assert state.health_data_loaded is False
    assert state.health_data_loading is False
    assert refresh_mock.call_count == 2
    assert running_refresh_mock.call_count == 2


@pytest.mark.asyncio
async def test_load_health_data_early_return_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    """load_health_data should return early for loading/loaded/not-file-loaded guards."""
    with patch("ui.layout.render_health_data_tab.refresh") as refresh_mock:
        monkeypatch.setattr(state, "health_data_loading", True)
        monkeypatch.setattr(state, "health_data_loaded", False)
        monkeypatch.setattr(state, "file_loaded", True)
        await layout.load_health_data(force=True)
        refresh_mock.assert_not_called()

        monkeypatch.setattr(state, "health_data_loading", False)
        monkeypatch.setattr(state, "health_data_loaded", True)
        await layout.load_health_data(force=False)
        refresh_mock.assert_not_called()

        monkeypatch.setattr(state, "health_data_loaded", False)
        monkeypatch.setattr(state, "file_loaded", False)
        await layout.load_health_data(force=True)
        refresh_mock.assert_not_called()


@pytest.mark.asyncio
async def test_load_health_data_does_not_refresh_running_when_tab_not_selected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """load_health_data should avoid running-tab refresh work when tab is inactive."""
    monkeypatch.setattr(state, "health_data_loading", False)
    monkeypatch.setattr(state, "health_data_loaded", False)
    monkeypatch.setattr(state, "health_data_cp_loading", state.health_data_cp_loading)
    monkeypatch.setattr(state, "file_loaded", True)
    monkeypatch.setattr(state, "health_data_graphs", {})
    monkeypatch.setattr(state, "selected_main_tab", "summary")

    with (
        patch("ui.layout.render_health_data_tab.refresh"),
        patch("ui.layout.render_running_health_graphs.refresh") as running_refresh_mock,
        patch("ui.layout.asyncio.to_thread", new=AsyncMock(return_value={"heart_rate": {}})),
    ):
        await layout.load_health_data(force=True)
    running_refresh_mock.assert_not_called()


def test_refresh_summary_metrics_updates_values_and_display(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Summary refresh should populate both raw metrics and formatted display values."""
    workouts_mock = MagicMock()
    workouts_mock.get_count.return_value = 7
    workouts_mock.get_total_distance.return_value = 42.0
    workouts_mock.get_total_duration.return_value = 3.5
    workouts_mock.get_total_elevation.return_value = 1.2
    workouts_mock.get_total_calories.return_value = 1234

    monkeypatch.setattr(state, "workouts", workouts_mock)
    monkeypatch.setattr(state, "selected_activity_type", "Running")
    monkeypatch.setattr(state, "metrics", dict(state.metrics))
    monkeypatch.setattr(state, "metrics_display", dict(state.metrics_display))

    layout._refresh_summary_metrics()  # type: ignore[attr-defined]

    assert state.metrics["count"] == 7
    assert state.metrics["distance"] == pytest.approx(42.0)  # type: ignore[arg-type]
    assert state.metrics["duration"] == pytest.approx(3.5)  # type: ignore[arg-type]
    assert state.metrics["elevation"] == pytest.approx(1.2)  # type: ignore[arg-type]
    assert state.metrics["calories"] == 1234
    assert state.metrics_display["count"] == "7"


def test_set_longest_metric_from_details_branches(monkeypatch: pytest.MonkeyPatch) -> None:
    """Longest-workout helper should handle no details and invalid numeric payloads."""
    monkeypatch.setattr(state, "metrics", dict(state.metrics))
    monkeypatch.setattr(state, "metrics_display", dict(state.metrics_display))
    monkeypatch.setattr(state, "metrics_tooltip", dict(state.metrics_tooltip))
    monkeypatch.setattr(state, "metrics_workout_index", dict(state.metrics_workout_index))
    summary_tab.set_longest_metric_from_details("longest_run", None, "en")
    assert state.metrics_tooltip["longest_run"] == "No data"

    details = {
        "distance": "bad",
        "date": datetime(2025, 2, 3),
        "duration": "oops",
    }
    summary_tab.set_longest_metric_from_details("longest_run", details, "en")
    assert state.metrics["longest_run"] == pytest.approx(0.0)  # type: ignore[arg-type]
    assert state.metrics_display["longest_run"] == "0.0"
    assert state.metrics_tooltip["longest_run"] == "2/3/25"

    duration_only = {"distance": 12.3, "duration": 3661}
    summary_tab.set_longest_metric_from_details("longest_run", duration_only, "en")
    assert state.metrics_tooltip["longest_run"] == "1 h 01 min 01 s"

    no_date_no_duration = {"distance": 1.0}
    summary_tab.set_longest_metric_from_details("longest_run", no_date_no_duration, "en")
    assert state.metrics_tooltip["longest_run"] == "No data"


def test_set_longest_metric_from_details_rejects_zero_divisor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Personal-record helper should raise for invalid zero value_divisor."""
    monkeypatch.setattr(state, "metrics", dict(state.metrics))
    monkeypatch.setattr(state, "metrics_display", dict(state.metrics_display))
    monkeypatch.setattr(state, "metrics_workout_index", dict(state.metrics_workout_index))
    with pytest.raises(ValueError, match="value_divisor must not be zero"):
        summary_tab.set_longest_metric_from_details(
            "longest_run",
            {"value": 10.0},
            "en",
            details_value_key="value",
            value_divisor=0.0,
        )


def test_set_longest_metric_from_details_supports_display_options(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Personal-record helper should support precision, integer, and hh:mm displays."""
    monkeypatch.setattr(state, "metrics", dict(state.metrics))
    monkeypatch.setattr(state, "metrics_display", dict(state.metrics_display))
    monkeypatch.setattr(state, "metrics_tooltip", dict(state.metrics_tooltip))
    monkeypatch.setattr(state, "metrics_workout_index", dict(state.metrics_workout_index))
    summary_tab.set_longest_metric_from_details(
        "longest_swim",
        {"value": 1.236, "date": datetime(2025, 3, 4), "duration": 1200, "workout_index": 11},
        "en",
        details_value_key="value",
        decimal_places=2,
    )
    assert state.metrics_display["longest_swim"] == "1.24"
    assert state.metrics_tooltip["longest_swim"] == "3/4/25"
    assert state.metrics_workout_index["longest_swim"] == 11

    summary_tab.set_longest_metric_from_details(
        "most_calories_workout",
        {"value": 512.6, "date": datetime(2025, 3, 4), "workout_index": 12},
        "en",
        details_value_key="value",
        round_to_int=True,
    )
    assert state.metrics_display["most_calories_workout"] == "513"

    summary_tab.set_longest_metric_from_details(
        "longest_duration_workout",
        {"value": 7260.0, "date": datetime(2025, 3, 4), "workout_index": 13},
        "en",
        details_value_key="value",
        display_as_hours_minutes=True,
    )
    assert state.metrics_display["longest_duration_workout"] == "2 h 01 min"


def test_refresh_longest_workout_metrics_uses_expected_activity_groups(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Longest metrics refresh should query expected activity groups and map results."""
    workouts_mock = MagicMock()
    workouts_mock.get_workout_record_details.side_effect = [
        {"value": 12.0, "date": datetime(2025, 1, 1), "duration": 3600},
        None,
        {"value": 40.0, "date": datetime(2025, 1, 2), "duration": 5400},
        {"value": 3.2, "date": datetime(2025, 1, 3), "duration": 2200},
        {"value": 400.0, "date": datetime(2025, 1, 4), "duration": 3000},
        {"value": 200.0, "date": datetime(2025, 1, 5), "duration": 2800},
        {"value": 7200.0, "date": datetime(2025, 1, 6), "duration": 7200},
        {"value": 900.0, "date": datetime(2025, 1, 7), "duration": 1800},
    ]

    monkeypatch.setattr(state, "workouts", workouts_mock)
    monkeypatch.setattr(state, "metrics", dict(state.metrics))
    monkeypatch.setattr(state, "metrics_display", dict(state.metrics_display))
    monkeypatch.setattr(state, "metrics_tooltip", dict(state.metrics_tooltip))
    monkeypatch.setattr(state, "metrics_workout_index", dict(state.metrics_workout_index))
    with patch("ui.layout.get_language", return_value="en"):
        layout._refresh_longest_workout_metrics()  # type: ignore[attr-defined]

    calls = workouts_mock.get_workout_record_details.call_args_list
    assert calls[0].kwargs["activity_types"] == ["Running"]
    assert calls[1].kwargs["activity_types"] == ["Walking", "Hiking"]
    assert calls[2].kwargs["activity_types"] == ["Cycling"]
    assert calls[3].kwargs["activity_types"] == ["Swimming"]
    assert calls[4].kwargs["activity_types"] == ["Running"]
    assert calls[5].kwargs["activity_types"] == ["Walking", "Hiking"]
    assert calls[6].kwargs["activity_types"] is None
    assert calls[7].kwargs["activity_types"] is None


def test_render_activity_select_wires_binding_and_callback() -> None:
    """render_activity_select should wire options, callback and state binding."""
    select_component = DummyComponent()

    with (
        patch("ui.layout.ui.select", return_value=select_component) as select_mock,
        patch("ui.layout.build_activity_select_options", return_value={"All": "All"}),
    ):
        layout.render_activity_select.func()

    assert select_mock.call_count == 1
    kwargs = select_mock.call_args.kwargs
    assert kwargs["on_change"] is layout.refresh_data


@pytest.mark.asyncio
async def test_reset_state_helpers_cancel_inflight_tasks(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reset helpers should cancel in-flight tasks and reset cached state."""
    best_task = asyncio.create_task(asyncio.sleep(60))
    health_task = asyncio.create_task(asyncio.sleep(60))

    monkeypatch.setattr(state, "best_segments_task", best_task)
    monkeypatch.setattr(state, "best_segments_loading", True)
    monkeypatch.setattr(state, "best_segments_rows", [{"id": "x"}])
    monkeypatch.setattr(state, "best_segments_loaded", True)
    monkeypatch.setattr(state, "health_data_task", health_task)
    monkeypatch.setattr(state, "health_data_loading", True)
    monkeypatch.setattr(state, "health_data_loaded", True)
    monkeypatch.setattr(state, "health_data_cp_loading", state.health_data_cp_loading)
    monkeypatch.setattr(state, "health_data_graphs", {"heart_rate": {"2025-01": 60.0}})

    layout._reset_best_segments_state()  # type: ignore[attr-defined]
    layout._reset_health_data_state()  # type: ignore[attr-defined]

    await asyncio.sleep(0)
    assert best_task.cancelled()
    assert health_task.cancelled()

    assert state.best_segments_task is None
    assert state.best_segments_loading is False
    assert not state.best_segments_rows
    assert state.best_segments_loaded is False

    assert state.health_data_task is None
    assert state.health_data_loading is False
    assert state.health_data_loaded is False
    assert state.health_data_graphs["heart_rate"] == {}


def test_refresh_data_schedules_load_for_selected_tab(monkeypatch: pytest.MonkeyPatch) -> None:
    """refresh_data should only schedule deferred loading for the active tab."""
    with (
        patch("ui.layout._refresh_summary_metrics"),
        patch("ui.layout._refresh_longest_workout_metrics"),
        patch("ui.layout._reset_best_segments_state"),
        patch("ui.layout._reset_health_data_state"),
        patch("ui.layout.render_activity_graphs.refresh"),
        patch("ui.layout.render_recovery_recommendation.refresh"),
        patch("ui.layout.render_trends_graphs.refresh"),
        patch("ui.layout.render_running_tab.refresh"),
        patch("ui.layout.render_health_data_tab.refresh"),
        patch("ui.layout.render_best_segments_tab.refresh"),
        patch("ui.layout.render_distance_range_selector.refresh"),
        patch("ui.layout.render_duration_range_selector.refresh"),
        patch("ui.layout.render_workout_table.refresh"),
        patch("ui.layout.render_performance_predictions_tab.refresh") as predictions_refresh,
        patch("ui.layout.schedule_best_segments_load") as best_mock,
        patch("ui.layout.schedule_health_data_load") as health_mock,
    ):
        monkeypatch.setattr(
            state,
            "selected_main_tab",
            "running",
        )
        layout.refresh_data()
        best_mock.assert_not_called()
        health_mock.assert_called_once()

        best_mock.reset_mock()
        health_mock.reset_mock()
        monkeypatch.setattr(
            state,
            "selected_main_tab",
            "health_data",
        )
        layout.refresh_data()
        health_mock.assert_called_once()
        best_mock.assert_not_called()

        best_mock.reset_mock()
        health_mock.reset_mock()
        monkeypatch.setattr(state, "selected_main_tab", "running")
        monkeypatch.setattr(state, "selected_running_tab", "best_segments")
        layout.refresh_data()
        best_mock.assert_called_once()
        health_mock.assert_not_called()

        best_mock.reset_mock()
        monkeypatch.setattr(state, "selected_running_tab", "performance_predictions")
        layout.refresh_data()
        predictions_refresh.assert_called_once()
        best_mock.assert_not_called()
        health_mock.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("selected_main", "selected_running", "requested", "refresh_expected"),
    [
        ("running", "statistics", "running", True),
        ("running", "best_segments", "running", False),
        ("summary", "statistics", "running", False),
    ],
)
async def test_deferred_tab_refresh_only_updates_active_running_statistics(
    monkeypatch: pytest.MonkeyPatch,
    selected_main: str,
    selected_running: str,
    requested: str,
    refresh_expected: bool,
) -> None:
    monkeypatch.setattr(state, "selected_main_tab", selected_main)
    monkeypatch.setattr(state, "selected_running_tab", selected_running)
    with patch("ui.layout.render_running_tab.refresh") as refresh:
        await layout._refresh_selected_tab_content(requested)

    assert refresh.call_count == int(refresh_expected)


def test_date_range_change_refreshes_views_and_invalidates_predictions() -> None:
    with (
        patch("ui.layout.refresh_data") as refresh,
        patch("ui.layout.invalidate_performance_predictions") as invalidate,
    ):
        layout._handle_date_range_change()

    refresh.assert_called_once_with()
    invalidate.assert_called_once_with()


def test_render_left_drawer_renders_export_actions() -> None:
    """Left drawer should include both JSON and CSV export actions."""
    with (
        patch("ui.layout.ui.left_drawer", return_value=DummyContext()),
        patch("ui.layout.ui.label", return_value=DummyContext()),
        patch("ui.layout.render_activity_select") as activity_mock,
        patch("ui.layout.render_date_range_selector") as date_mock,
        patch("ui.layout.render_period_selector") as period_mock,
        patch("ui.layout.ui.separator"),
        patch("ui.layout.ui.dropdown_button", return_value=DummyContext()),
        patch("ui.layout.ui.button", return_value=DummyContext()) as button_mock,
    ):
        layout.render_left_drawer()

    activity_mock.assert_called_once()
    date_mock.assert_called_once()
    period_mock.assert_called_once()
    labels = [call.args[0] for call in button_mock.call_args_list if call.args]
    assert "to JSON" in labels
    assert "to CSV" in labels


@pytest.mark.asyncio
async def test_pick_file_notifies_or_sets_input_value(monkeypatch: pytest.MonkeyPatch) -> None:
    """pick_file should notify when no file selected and update state when selected."""
    monkeypatch.setattr(state, "input_file", SimpleNamespace(value=""), raising=False)

    with (
        patch("ui.layout.LocalFilePicker", new=AsyncMock(return_value=[])),
        patch("ui.layout.ui.notify") as notify_mock,
    ):
        await layout.pick_file()
    notify_mock.assert_called_once_with("No file selected")

    with patch("ui.layout.LocalFilePicker", new=AsyncMock(return_value=["C:/x.zip"])):
        await layout.pick_file()
    assert state.input_file.value == "C:/x.zip"


@pytest.mark.asyncio
async def test_load_file_guards(monkeypatch: pytest.MonkeyPatch) -> None:
    """Loading requires a selected file and rejects concurrent invocations."""
    monkeypatch.setattr(state, "input_file", SimpleNamespace(value=""), raising=False)
    monkeypatch.setattr(state, "loading", False)
    with patch("ui.layout.ui.notify") as notify_mock:
        await layout.load_file()
    notify_mock.assert_called_once_with("Please select an Apple Health export file first.")

    monkeypatch.setattr(state.input_file, "value", "C:/export.zip")
    monkeypatch.setattr(state, "loading", True)
    with patch("ui.layout.asyncio.to_thread", new=AsyncMock()) as thread_mock:
        await layout.load_file()
    thread_mock.assert_not_called()


@pytest.mark.asyncio
@pytest.mark.parametrize("predictions_selected", [False, True])
async def test_load_file_success(
    monkeypatch: pytest.MonkeyPatch, predictions_selected: bool
) -> None:
    """Successful parsing updates the data and reports progress."""
    monkeypatch.setattr(state, "input_file", SimpleNamespace(value="C:/export.zip"), raising=False)
    monkeypatch.setattr(state, "loading", False)
    monkeypatch.setattr(state, "loading_status", "")
    monkeypatch.setattr(state, "file_loaded", False)
    monkeypatch.setattr(
        state, "selected_main_tab", "running" if predictions_selected else "summary"
    )
    monkeypatch.setattr(state, "selected_running_tab", "performance_predictions")
    monkeypatch.setattr(state, "activity_options", list(state.activity_options))
    monkeypatch.setattr(state, "workouts", state.workouts)
    monkeypatch.setattr(state, "records_by_type", state.records_by_type)
    workouts = MagicMock()
    records = MagicMock()

    def _to_thread_success(_func: Any, _path: str, progress_callback: Any) -> Any:
        progress_callback(55, "Building")
        assert state.loading_status.startswith("55% -")
        return workouts, ["All", "Running"], records

    fake_loop = SimpleNamespace(call_soon_threadsafe=lambda callback: callback())
    with (
        patch("ui.layout.asyncio.get_running_loop", return_value=fake_loop),
        patch("ui.layout.asyncio.to_thread", new=AsyncMock(side_effect=_to_thread_success)),
        patch("ui.layout.render_activity_select.refresh") as activity_refresh,
        patch("ui.layout.render_date_range_selector.refresh") as date_refresh,
        patch("ui.layout.reset_performance_predictions") as reset_predictions,
        patch("ui.layout.schedule_performance_predictions_load") as schedule_predictions,
        patch("ui.layout.refresh_data") as refresh_data_mock,
        patch("ui.layout.ui.notify") as notify_mock,
    ):
        await layout.load_file()

    assert state.workouts is workouts
    assert state.records_by_type is records
    assert state.file_loaded is True
    assert state.activity_options == ["All", "Running"]
    activity_refresh.assert_called_once()
    date_refresh.assert_called_once()
    reset_predictions.assert_called_once()
    refresh_data_mock.assert_called_once()
    assert schedule_predictions.call_count == int(predictions_selected)
    notify_mock.assert_called_once_with("File parsed successfully.")
    assert state.loading is False
    assert state.loading_status == ""


@pytest.mark.asyncio
async def test_load_file_error(monkeypatch: pytest.MonkeyPatch) -> None:
    """A parse error is reported and loading state is cleared."""
    monkeypatch.setattr(state, "input_file", SimpleNamespace(value="C:/export.zip"), raising=False)
    monkeypatch.setattr(state, "loading", False)
    monkeypatch.setattr(state, "loading_status", "")
    with (
        patch("ui.layout.asyncio.to_thread", new=AsyncMock(side_effect=RuntimeError("bad zip"))),
        patch("ui.layout.ui.notify") as notify_mock,
    ):
        await layout.load_file()

    notify_mock.assert_called_once()
    assert "Error parsing file:" in notify_mock.call_args.args[0]
    assert state.loading is False
    assert state.loading_status == ""


def test_render_period_selector_period_change_schedules_health_load_on_health_tab(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Changing trends period should schedule health-data reload when health tab is active."""

    class _DummyRadio:
        def __init__(self, _options: dict[str, str], on_change: Any = None) -> None:
            self.on_change = on_change

        def bind_value(self, *_args: Any, **_kwargs: Any) -> _DummyRadio:
            """Simulate binding that returns self for chaining."""
            return self

        def props(self, *_args: Any, **_kwargs: Any) -> _DummyRadio:
            """Simulate setting props that returns self for chaining."""
            return self

    radios: list[_DummyRadio] = []

    def _radio_factory(options: dict[str, str], on_change: Any = None) -> _DummyRadio:
        radio = _DummyRadio(options, on_change)
        radios.append(radio)
        return radio

    monkeypatch.setattr(state, "selected_main_tab", "health_data")
    with (
        patch("ui.layout.ui.label"),
        patch("ui.layout.ui.radio", side_effect=_radio_factory),
        patch("ui.layout.render_trends_graphs") as render_trends_graphs_mock,
        patch("ui.layout.render_health_data_tab") as render_health_data_tab_mock,
        patch("ui.layout.render_running_tab") as render_running_tab_mock,
        patch("ui.layout._reset_health_data_state"),
        patch("ui.layout.schedule_health_data_load") as schedule_mock,
    ):
        layout.render_period_selector()
        radios[0].on_change()

    render_trends_graphs_mock.refresh.assert_called_once()
    render_health_data_tab_mock.refresh.assert_called_once()
    render_running_tab_mock.refresh.assert_not_called()
    schedule_mock.assert_called_once()


def test_render_body_health_data_tab_change_schedules_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switching to the health_data tab should schedule health-data loading."""
    tabs_created: list[DummyTabs] = []
    fake_app = SimpleNamespace(storage=SimpleNamespace(user={"input_file_path": ""}))

    def _tabs_factory(*args: Any, on_change: Any = None) -> DummyTabs:
        callback = on_change if on_change is not None else (args[0] if args else None)
        tabs = DummyTabs(on_change=callback)
        tabs_created.append(tabs)
        return tabs

    monkeypatch.setattr(state, "selected_main_tab", "summary")
    monkeypatch.setattr(layout, "render_best_segments_tab", MagicMock())
    monkeypatch.setattr(layout, "render_performance_predictions_tab", MagicMock())
    with (
        patch("ui.layout.ui.row", return_value=DummyContext()),
        patch("ui.layout.ui.input", return_value=DummyComponent()),
        patch("ui.layout.ui.button", return_value=DummyComponent()),
        patch("ui.layout.ui.spinner", return_value=DummyComponent()),
        patch("ui.layout.ui.label", return_value=DummyComponent()),
        patch("ui.layout.app", fake_app),
        patch("ui.layout.ui.tabs", side_effect=_tabs_factory),
        patch(
            "ui.layout.ui.tab",
            side_effect=lambda name, _label: DummyTab(name),  # type: ignore[arg-type]
        ),
        patch("ui.layout.ui.tab_panels", return_value=DummyContext()),
        patch("ui.layout.ui.tab_panel", return_value=DummyContext()),
        patch("ui.layout.stat_card"),
        patch("ui.layout.render_activity_graphs"),
        patch("ui.layout.render_trends_tab"),
        patch("ui.layout.render_health_data_tab") as health_tab_mock,
        patch("ui.layout.render_running_tab"),
        patch("ui.layout.render_workout_table"),
        patch("ui.layout.render_distance_range_selector"),
        patch("ui.layout.render_duration_range_selector"),
        patch("ui.layout.schedule_health_data_load") as health_load_mock,
    ):
        layout.render_body()
        on_change = tabs_created[0].on_change
        on_change(SimpleNamespace(value=SimpleNamespace(name="health_data")))

    health_tab_mock.refresh.assert_called_once()
    health_load_mock.assert_called_once()


def test_render_body_health_data_tab_change_does_not_schedule_refresh(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Switching to the health-data tab should not schedule selected-tab refresh."""
    tabs_created: list[DummyTabs] = []
    fake_app = SimpleNamespace(storage=SimpleNamespace(user={"input_file_path": ""}))

    def _tabs_factory(*args: Any, on_change: Any = None) -> DummyTabs:
        callback = on_change if on_change is not None else (args[0] if args else None)
        tabs = DummyTabs(on_change=callback)
        tabs_created.append(tabs)
        return tabs

    monkeypatch.setattr(state, "selected_main_tab", "summary")
    monkeypatch.setattr(layout, "render_best_segments_tab", MagicMock())
    monkeypatch.setattr(layout, "render_performance_predictions_tab", MagicMock())
    with (
        patch("ui.layout.ui.row", return_value=DummyContext()),
        patch("ui.layout.ui.input", return_value=DummyComponent()),
        patch("ui.layout.ui.button", return_value=DummyComponent()),
        patch("ui.layout.ui.spinner", return_value=DummyComponent()),
        patch("ui.layout.ui.label", return_value=DummyComponent()),
        patch("ui.layout.app", fake_app),
        patch("ui.layout.ui.tabs", side_effect=_tabs_factory),
        patch(
            "ui.layout.ui.tab",
            side_effect=lambda name, _label: DummyTab(name),  # type: ignore[arg-type]
        ),
        patch("ui.layout.ui.tab_panels", return_value=DummyContext()),
        patch("ui.layout.ui.tab_panel", return_value=DummyContext()),
        patch("ui.layout.stat_card"),
        patch("ui.layout.render_activity_graphs"),
        patch("ui.layout.render_trends_tab"),
        patch("ui.layout.render_health_data_tab"),
        patch("ui.layout.render_running_tab"),
        patch("ui.layout.render_workout_table"),
        patch("ui.layout.render_distance_range_selector"),
        patch("ui.layout.render_duration_range_selector"),
        patch("ui.layout.schedule_selected_tab_refresh") as refresh_mock,
        patch("ui.layout.schedule_health_data_load"),
    ):
        layout.render_body()
        on_change = tabs_created[0].on_change
        on_change(SimpleNamespace(value=SimpleNamespace(name="health_data")))

    refresh_mock.assert_not_called()
