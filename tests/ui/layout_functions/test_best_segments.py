"""Tests for ui.layout best-segments loading and rendering."""

from __future__ import annotations

from collections.abc import Callable
from contextlib import ExitStack
from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import pandas as pd
import pytest

import ui.best_segments as best_segments_module
from app_state import state
from logic.workout_manager import STANDARD_SEGMENT_DISTANCES
from ui import layout

from ._helpers import DummyComponent, DummyContext, DummyTab, DummyTable, DummyTabs


def _annotate_with_missing_power(df: pd.DataFrame, _running_power_df: object) -> pd.DataFrame:
    """Return a copy with missing segment power values."""
    result: pd.DataFrame = df.assign(segment_avg_power=None)
    return result


def _annotate_with_nan_power(df: pd.DataFrame, _running_power_df: object) -> pd.DataFrame:
    """Return a copy with NaN segment power values."""
    result: pd.DataFrame = df.assign(segment_avg_power=float("nan"))
    return result


def _annotate_passthrough(df: pd.DataFrame, _running_power_df: object) -> pd.DataFrame:
    """Return the unmodified DataFrame."""
    return df


class TestBestSegmentsTabData:
    """Tests for best-segments computation and async loading."""

    async def test_load_best_segments_data_formats_values(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Public loader should format rows with km, seconds, speed, and yyyy-mm-dd date."""
        workouts_mock = MagicMock()
        workouts_mock.get_best_segments.return_value = pd.DataFrame(
            [
                {
                    "startDate": pd.Timestamp("2025-09-16"),
                    "distance": 1000,
                    "duration_s": 404.0,
                }
            ]
        )
        workouts_mock.annotate_segments_with_power.side_effect = _annotate_with_missing_power

        monkeypatch.setattr(state, "workouts", workouts_mock)
        monkeypatch.setattr(state, "file_loaded", True)
        monkeypatch.setattr(state, "best_segments_rows", [])
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", False)

        with patch("ui.layout.render_best_segments_tab.refresh"):
            await layout.load_best_segments_data(force=True)

        assert state.best_segments_rows == [
            {
                "id": "1000",
                "distance": "1.0 km",
                "duration": "6 min 44 s",
                "elevation_change": "0.0 m",
                "elevation_gain": "–",
                "elevation_loss": "–",
                "average_speed": "8.91 km/h",
                "avg_power": "–",
                "avg_power_confidence_icon": "help_outline",
                "avg_power_confidence_tooltip": "No matching power data",
                "start_date": "9/16/25",
                "workout_ts": float(pd.Timestamp("2025-09-16").timestamp()),
                "children": [],
            }
        ]
        workouts_mock.get_best_segments.assert_called_once_with(
            distances=STANDARD_SEGMENT_DISTANCES,
            start_date=None,
            end_date=None,
        )

    async def test_load_best_segments_data_formats_special_distance_labels(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Distances under 1km are in meters, half/full marathon are shown by name."""
        workouts_mock = MagicMock()
        workouts_mock.get_best_segments.return_value = pd.DataFrame(
            [
                {
                    "startDate": pd.Timestamp("2025-09-16"),
                    "distance": 100,
                    "duration_s": 20.0,
                },
                {
                    "startDate": pd.Timestamp("2025-09-16"),
                    "distance": 21097,
                    "duration_s": 5000.0,
                },
                {
                    "startDate": pd.Timestamp("2025-09-16"),
                    "distance": 42195,
                    "duration_s": 10000.0,
                },
            ]
        )
        workouts_mock.annotate_segments_with_power.side_effect = _annotate_with_missing_power

        monkeypatch.setattr(state, "workouts", workouts_mock)
        monkeypatch.setattr(state, "file_loaded", True)
        monkeypatch.setattr(state, "best_segments_rows", [])
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", False)

        with patch("ui.layout.render_best_segments_tab.refresh"):
            await layout.load_best_segments_data(force=True)

        assert [row["distance"] for row in state.best_segments_rows] == [
            "100 m",
            "Half-marathon",
            "Marathon",
        ]
        assert [row["duration"] for row in state.best_segments_rows] == [
            "20 s",
            "1 h 23 min 20 s",
            "2 h 46 min 40 s",
        ]

    async def test_load_best_segments_data_renders_nan_power_as_dash(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """NaN segment power should be shown as missing value, not as literal nan W."""
        workouts_mock = MagicMock()
        workouts_mock.get_best_segments.return_value = pd.DataFrame(
            [
                {
                    "startDate": pd.Timestamp("2025-09-16"),
                    "distance": 1000,
                    "duration_s": 404.0,
                }
            ]
        )
        workouts_mock.annotate_segments_with_power.side_effect = _annotate_with_nan_power

        monkeypatch.setattr(state, "workouts", workouts_mock)
        monkeypatch.setattr(state, "file_loaded", True)
        monkeypatch.setattr(state, "best_segments_rows", [])
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", False)

        with patch("ui.layout.render_best_segments_tab.refresh"):
            await layout.load_best_segments_data(force=True)

        assert state.best_segments_rows[0]["avg_power"] == "–"

    async def test_load_best_segments_data_formats_date_by_language(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Date formatting should follow selected language (fr: dd/mm/yyyy)."""

        workouts_mock = MagicMock()
        workouts_mock.get_best_segments.return_value = pd.DataFrame(
            [
                {
                    "startDate": pd.Timestamp("2025-09-16"),
                    "distance": 1000,
                    "duration_s": 404.0,
                }
            ]
        )
        workouts_mock.annotate_segments_with_power.side_effect = _annotate_with_missing_power

        monkeypatch.setattr(state, "workouts", workouts_mock)
        monkeypatch.setattr(state, "file_loaded", True)
        monkeypatch.setattr(state, "best_segments_rows", [])
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", False)

        with (
            patch("ui.best_segments.get_language", return_value="fr"),
            patch("ui.layout.render_best_segments_tab.refresh"),
        ):
            await layout.load_best_segments_data(force=True)

        assert state.best_segments_rows[0]["start_date"] == "16/09/2025"

    async def test_load_best_segments_data_populates_rows(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Loader should set loading flags, populate rows, and mark data as loaded."""

        expected_rows = [{"distance": "1.0 km"}]

        monkeypatch.setattr(state, "file_loaded", True)
        monkeypatch.setattr(state, "best_segments_rows", [])
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", False)

        with (
            patch("ui.layout.render_best_segments_tab.refresh") as refresh_mock,
            patch("ui.best_segments.asyncio.to_thread", new=AsyncMock(return_value=expected_rows)),
        ):
            await layout.load_best_segments_data()

        assert state.best_segments_rows == expected_rows
        assert state.best_segments_loaded is True
        assert state.best_segments_loading is False
        assert refresh_mock.call_count == 2

    async def test_load_best_segments_data_returns_early_when_file_not_loaded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Loader should do nothing when no export file is loaded."""

        monkeypatch.setattr(state, "file_loaded", False)
        monkeypatch.setattr(state, "best_segments_rows", [{"distance": "existing"}])
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", False)

        with (
            patch("ui.layout.render_best_segments_tab.refresh") as refresh_mock,
            patch("ui.best_segments.asyncio.to_thread", new=AsyncMock()) as to_thread_mock,
        ):
            await layout.load_best_segments_data()

        assert state.best_segments_rows == [{"distance": "existing"}]
        assert state.best_segments_loading is False
        assert state.best_segments_loaded is False
        refresh_mock.assert_not_called()
        to_thread_mock.assert_not_called()

    async def test_load_best_segments_data_returns_early_when_already_loading(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Concurrent calls should return immediately when loading is already in progress."""

        monkeypatch.setattr(state, "file_loaded", True)
        monkeypatch.setattr(state, "best_segments_loading", True)
        monkeypatch.setattr(state, "best_segments_loaded", False)

        with (
            patch("ui.layout.render_best_segments_tab.refresh") as refresh_mock,
            patch("ui.best_segments.asyncio.to_thread", new=AsyncMock()) as to_thread_mock,
        ):
            await layout.load_best_segments_data(force=True)

        refresh_mock.assert_not_called()
        to_thread_mock.assert_not_called()
        assert state.best_segments_loading is True

    async def test_load_best_segments_data_returns_early_when_loaded_and_not_forced(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Cached results should not be recomputed unless force=True."""

        monkeypatch.setattr(state, "file_loaded", True)
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", True)

        with (
            patch("ui.layout.render_best_segments_tab.refresh") as refresh_mock,
            patch("ui.best_segments.asyncio.to_thread", new=AsyncMock()) as to_thread_mock,
        ):
            await layout.load_best_segments_data(force=False)

        refresh_mock.assert_not_called()
        to_thread_mock.assert_not_called()

    def test_build_best_segments_rows_skips_empty_groups(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Groups with no records should be ignored instead of raising errors."""

        class _GroupFrame:
            """Minimal frame-like object exposing only methods used by builder."""

            def __init__(self, records: list[Any]) -> None:
                """Store tuple-like records to return from itertuples."""
                self._records = records

            def sort_values(self, _column: str) -> _GroupFrame:
                """Return self to mimic DataFrame sorting chain."""
                return self

            def itertuples(self, index: bool = False) -> list[Any]:
                """Return prebuilt records in tuple-like form."""
                _ = index
                return self._records

        class _BestSegmentsFrame:
            """Minimal frame-like object exposing only groupby used by builder."""

            def __init__(self, groups: list[tuple[str, _GroupFrame]]) -> None:
                """Store grouped records to be yielded by groupby."""
                self._groups = groups

            def groupby(self, _key: str, sort: bool = True) -> list[tuple[str, _GroupFrame]]:
                """Return predefined groups regardless of key/sort arguments."""
                _ = sort
                return self._groups

        empty_group = _GroupFrame([])
        valid_group = _GroupFrame(
            [
                SimpleNamespace(
                    distance=5000.0,
                    duration_s=1500.0,
                    startDate=pd.Timestamp("2025-09-17"),
                ),
            ]
        )

        workouts_mock = MagicMock()
        workouts_mock.get_best_segments.return_value = _BestSegmentsFrame(
            [("1000", empty_group), ("5000", valid_group)]
        )
        workouts_mock.annotate_segments_with_power.side_effect = _annotate_passthrough

        monkeypatch.setattr(state, "workouts", workouts_mock)
        monkeypatch.setattr(state, "date_range_text", "")
        build_rows = cast(
            Callable[[], list[dict[str, Any]]],
            getattr(best_segments_module, "_build_best_segments_rows"),
        )
        with patch("ui.best_segments.get_language", return_value="en"):
            rows = build_rows()

        assert len(rows) == 1
        assert rows[0]["id"] == "5000"
        assert rows[0]["distance"] == "5.0 km"

    async def test_load_best_segments_data_logs_and_resets_when_background_fails(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Background compute errors should be logged and loading flag reset."""

        monkeypatch.setattr(state, "file_loaded", True)
        monkeypatch.setattr(state, "best_segments_rows", [])
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", False)

        with (
            patch("ui.layout.render_best_segments_tab.refresh") as refresh_mock,
            patch("ui.best_segments._logger.exception") as exception_mock,
            patch(
                "ui.best_segments.asyncio.to_thread",
                new=AsyncMock(side_effect=RuntimeError("boom")),
            ),
        ):
            await layout.load_best_segments_data(force=True)

        exception_mock.assert_called_once()
        assert state.best_segments_loading is False
        assert state.best_segments_loaded is False
        assert refresh_mock.call_count == 2

    async def test_load_best_segments_data_skips_rows_without_start_date(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Rows without a valid startDate should be filtered out during loading."""

        workouts_mock = MagicMock()
        workouts_mock.get_best_segments.return_value = pd.DataFrame(
            [
                {
                    "startDate": None,
                    "distance": 1000,
                    "duration_s": 404.0,
                }
            ]
        )
        workouts_mock.annotate_segments_with_power.side_effect = _annotate_with_missing_power

        monkeypatch.setattr(state, "workouts", workouts_mock)
        monkeypatch.setattr(state, "file_loaded", True)
        monkeypatch.setattr(state, "best_segments_rows", [])
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", False)

        with patch("ui.layout.render_best_segments_tab.refresh"):
            await layout.load_best_segments_data(force=True)

        assert state.best_segments_rows == []
        assert state.best_segments_loaded is True


class TestBestSegmentsTabRendering:
    """Tests for best-segments tab rendering branches."""

    def test_render_best_segments_tab_shows_loading_state(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Loading flag should render spinner state and skip table rendering."""

        monkeypatch.setattr(state, "best_segments_loading", True)
        monkeypatch.setattr(state, "best_segments_loaded", False)

        with (
            patch("ui.best_segments.ui.card", return_value=DummyContext()),
            patch("ui.best_segments.ui.row", return_value=DummyContext()),
            patch("ui.best_segments.ui.spinner") as spinner_mock,
            patch("ui.best_segments.ui.label") as label_mock,
            patch("ui.best_segments.ui.table") as table_mock,
        ):
            layout.render_best_segments_tab.func()

        spinner_mock.assert_called_once()
        assert any(
            "Loading best segments" in str(call.args[0])
            for call in label_mock.call_args_list
            if call.args
        )
        table_mock.assert_not_called()

    def test_render_best_segments_tab_renders_table_and_slots_when_loaded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Loaded state should render table with custom header/body slots."""
        table_stub = DummyTable()

        monkeypatch.setattr(
            state,
            "best_segments_rows",
            [
                {
                    "id": "1000",
                    "distance": "1.0 km",
                    "duration": "6 min 44 s",
                    "elevation_change": "1.0 m",
                    "average_speed": "8.91 km/h",
                    "avg_power": "–",
                    "start_date": "09/16/2025",
                    "children": [],
                }
            ],
        )
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", True)

        with (
            patch("ui.best_segments.ui.card", return_value=DummyContext()),
            patch("ui.best_segments.ui.label", return_value=DummyComponent()),
            patch("ui.best_segments.ui.table", return_value=table_stub) as table_mock,
        ):
            layout.render_best_segments_tab.func()

        table_mock.assert_called_once()
        assert len(table_stub.slots) == 2
        assert table_stub.slots[0][0] == "header"
        assert table_stub.slots[1][0] == "body"
        columns = {column["name"] for column in table_mock.call_args.kwargs["columns"]}
        assert {"elevation_change", "elevation_gain", "elevation_loss"} <= columns
        assert "child.elevation_gain" in table_stub.slots[1][1]
        assert "child.elevation_loss" in table_stub.slots[1][1]

    def test_render_best_segments_tab_only_one_table_when_loaded(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Loaded state with no CP card should render exactly one table."""

        table_stub = DummyTable()

        monkeypatch.setattr(state, "best_segments_rows", [])
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", True)

        with (
            patch("ui.best_segments.ui.card", return_value=DummyContext()),
            patch("ui.best_segments.ui.label", return_value=DummyComponent()),
            patch("ui.best_segments.ui.table", return_value=table_stub) as table_mock,
        ):
            layout.render_best_segments_tab.func()

        # Only the best-segments table; CP card was removed
        table_mock.assert_called_once()

    def test_render_best_segments_tab_registers_open_segment_detail_handler(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Loaded state should register an 'open_segment_detail' event handler on the table."""
        table_stub = DummyTable()

        monkeypatch.setattr(state, "best_segments_rows", [])
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", True)

        with (
            patch("ui.best_segments.ui.card", return_value=DummyContext()),
            patch("ui.best_segments.ui.label", return_value=DummyComponent()),
            patch("ui.best_segments.ui.table", return_value=table_stub),
        ):
            layout.render_best_segments_tab.func()

        assert "open_segment_detail" in table_stub._event_handlers

    def test_render_best_segments_tab_event_handler_opens_detail(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """Firing 'open_segment_detail' with a known timestamp should open the workout modal."""
        table_stub = DummyTable()
        opened_indices: list[int] = []

        ts = float(pd.Timestamp("2025-09-16").timestamp())
        workout_row = {"date_sort": ts, "id": "some_id"}

        monkeypatch.setattr(state, "best_segments_rows", [])
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", True)

        with (
            patch("ui.best_segments.ui.card", return_value=DummyContext()),
            patch("ui.best_segments.ui.label", return_value=DummyComponent()),
            patch("ui.best_segments.ui.table", return_value=table_stub),
            patch("ui.best_segments._build_workout_rows", return_value=[workout_row]),
            patch(
                "ui.best_segments.create_workout_detail_modal",
                return_value=lambda idx: opened_indices.append(idx),
            ),
        ):
            layout.render_best_segments_tab.func()
            # Fire the event inside the patch context: the handler performs
            # lazy initialisation on first call, so the patches must be active.
            table_stub.fire("open_segment_detail", ts)

        assert opened_indices == [0]


class TestBestSegmentsHelpers:
    """Unit tests for the pure helper functions in ui.best_segments."""

    def test_resolve_confidence_key_returns_key_when_known(self) -> None:
        """Known power_confidence values should be returned directly."""
        from ui.best_segments import _resolve_confidence_key

        assert _resolve_confidence_key(None, "measured") == "measured"
        assert _resolve_confidence_key(None, "overlap_estimated") == "overlap_estimated"
        assert _resolve_confidence_key(None, "workout_fallback") == "workout_fallback"
        assert _resolve_confidence_key(None, "missing") == "missing"

    def test_resolve_confidence_key_returns_measured_for_unknown_key_with_power(self) -> None:
        """Unknown confidence key with valid power_w should resolve to 'measured'."""
        from ui.best_segments import _resolve_confidence_key

        assert _resolve_confidence_key(250.0, "some_unknown_key") == "measured"
        assert _resolve_confidence_key(0.0, None) == "measured"

    def test_resolve_confidence_key_returns_missing_for_unknown_key_without_power(self) -> None:
        """Unknown confidence key with missing power_w should resolve to 'missing'."""
        from ui.best_segments import _resolve_confidence_key

        assert _resolve_confidence_key(None, "unknown") == "missing"
        assert _resolve_confidence_key(None, None) == "missing"

    def test_format_speed_zero_duration_returns_zero(self) -> None:
        """Speed should be 0.00 when duration_s is zero or negative."""
        from ui.best_segments import _format_speed

        result = _format_speed(10000.0, 0.0, "km")
        assert result == "0.00 km/h"

        result_neg = _format_speed(10000.0, -5.0, "km")
        assert result_neg == "0.00 km/h"

    def test_format_speed_imperial(self) -> None:
        """Speed in mi/h should be returned when distance_unit is 'mi'."""
        from ui.best_segments import _format_speed
        from units import METERS_TO_MILES

        distance_m = 1609.344  # exactly 1 mile
        duration_s = 3600.0  # 1 hour → 1.00 mi/h
        result = _format_speed(distance_m, duration_s, "mi")
        expected_speed = (distance_m * METERS_TO_MILES) / (duration_s / 3600)
        assert result == f"{expected_speed:.2f} mi/h"

    def test_format_elevation_imperial(self) -> None:
        """Elevation in feet should be returned when elevation_unit is 'ft'."""
        from ui.best_segments import _format_elevation
        from units import METERS_TO_FEET

        result = _format_elevation(100.0, "ft")
        expected = f"{100.0 * METERS_TO_FEET:.1f} ft"
        assert result == expected

    def test_format_elevation_metric(self) -> None:
        """Elevation in metres should be returned when elevation_unit is 'm'."""
        from ui.best_segments import _format_elevation

        assert _format_elevation(50.5, "m") == "50.5 m"

    async def test_load_best_segments_data_uses_imperial_units(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        """When unit system is imperial, segments should show mi and ft."""

        workouts_mock = MagicMock()
        workouts_mock.get_best_segments.return_value = pd.DataFrame(
            [
                {
                    "startDate": pd.Timestamp("2025-09-16"),
                    "distance": 1609.344,  # 1 mile
                    "duration_s": 600.0,
                    "elevation_change_m": 0.3048,  # 1 foot
                }
            ]
        )
        workouts_mock.annotate_segments_with_power.side_effect = _annotate_with_missing_power

        monkeypatch.setattr(state, "workouts", workouts_mock)
        monkeypatch.setattr(state, "file_loaded", True)
        monkeypatch.setattr(state, "best_segments_rows", [])
        monkeypatch.setattr(state, "best_segments_loading", False)
        monkeypatch.setattr(state, "best_segments_loaded", False)

        with (
            patch("ui.layout.render_best_segments_tab.refresh"),
            patch("ui.best_segments.get_distance_unit", return_value="mi"),
            patch("ui.best_segments.get_elevation_unit", return_value="ft"),
        ):
            await layout.load_best_segments_data(force=True)

        assert state.best_segments_rows
        row = state.best_segments_rows[0]
        assert row["distance"].endswith("mi")
        assert row["elevation_change"].endswith("ft")
        assert row["average_speed"].endswith("mi/h")


def test_render_body_tab_change_to_running_schedules_async_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Selecting the running tab should schedule async loading."""
    tabs_created: list[DummyTabs] = []
    fake_app = SimpleNamespace(storage=SimpleNamespace(user={"input_file_path": ""}))

    def _tabs_factory(on_change: Any = None) -> DummyTabs:
        tabs = DummyTabs(on_change=on_change)
        tabs_created.append(tabs)
        return tabs

    def _tab_factory(name: str, _label: str) -> DummyTab:
        return DummyTab(name)

    monkeypatch.setattr(state, "file_loaded", True)
    with ExitStack() as stack:
        monkeypatch.setattr(layout, "render_best_segments_tab", MagicMock())
        monkeypatch.setattr(layout, "render_performance_predictions_tab", MagicMock())
        stack.enter_context(patch("ui.layout.ui.row", return_value=DummyContext()))
        stack.enter_context(patch("ui.layout.ui.input", return_value=DummyComponent()))
        stack.enter_context(patch("ui.layout.ui.button", return_value=DummyComponent()))
        stack.enter_context(patch("ui.layout.ui.spinner", return_value=DummyComponent()))
        stack.enter_context(patch("ui.layout.ui.label", return_value=DummyComponent()))
        stack.enter_context(patch("ui.layout.app", fake_app))
        stack.enter_context(patch("ui.layout.ui.tabs", side_effect=_tabs_factory))
        stack.enter_context(patch("ui.layout.ui.tab", side_effect=_tab_factory))
        stack.enter_context(patch("ui.layout.ui.tab_panels", return_value=DummyContext()))
        stack.enter_context(patch("ui.layout.ui.tab_panel", return_value=DummyContext()))
        stack.enter_context(patch("ui.layout.stat_card"))
        stack.enter_context(patch("ui.layout.render_activity_graphs"))
        stack.enter_context(patch("ui.layout.render_trends_tab"))
        stack.enter_context(patch("ui.layout.render_health_data_tab"))
        stack.enter_context(patch("ui.layout.render_running_tab"))
        stack.enter_context(patch("ui.layout.load_best_segments_data", new=AsyncMock()))
        stack.enter_context(patch("ui.layout.load_health_data", new=AsyncMock()))
        stack.enter_context(patch("ui.layout.render_workout_table"))
        stack.enter_context(patch("ui.layout.render_distance_range_selector"))
        stack.enter_context(patch("ui.layout.render_duration_range_selector"))
        create_task_mock = stack.enter_context(patch("ui.layout.asyncio.create_task"))

        def _close_coro(coro: Any) -> None:
            coro.close()

        create_task_mock.side_effect = _close_coro

        layout.render_body()
        assert tabs_created

        on_change = tabs_created[0].on_change
        assert on_change is not None
        on_change(SimpleNamespace(value=SimpleNamespace(name="running")))

    # Running Statistics schedules the tab refresh plus the CP/W' loader.
    assert create_task_mock.call_count == 2


def test_best_segments_tab_change_schedules_async_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Selecting the nested best-segments tab should schedule its loader."""
    monkeypatch.setattr(state, "selected_main_tab", "running")
    monkeypatch.setattr(state, "file_loaded", True)
    with patch("ui.layout.schedule_best_segments_load") as load_mock:
        layout._handle_running_tab_change("best_segments")

    load_mock.assert_called_once_with()


def test_performance_predictions_subtab_refreshes_and_schedules_load(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Selecting the nested prediction tab displays it and starts its initial load."""
    monkeypatch.setattr(state, "selected_main_tab", "running")
    monkeypatch.setattr(state, "file_loaded", True)

    with (
        patch("ui.layout.render_performance_predictions_tab.refresh") as refresh_mock,
        patch("ui.layout.schedule_performance_predictions_load") as load_mock,
    ):
        layout._handle_running_tab_change("performance_predictions")

    assert state.selected_running_tab == "performance_predictions"
    refresh_mock.assert_called_once_with()
    load_mock.assert_called_once_with()


def test_invalid_running_subtab_falls_back_to_statistics_without_loaded_file(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(state, "file_loaded", False)
    monkeypatch.setattr(state, "selected_running_tab", "best_segments")
    with (
        patch("ui.layout.schedule_selected_tab_refresh") as refresh,
        patch("ui.layout.schedule_health_data_load") as load,
    ):
        layout._handle_running_tab_change("invalid")

    assert state.selected_running_tab == "statistics"
    refresh.assert_not_called()
    load.assert_not_called()


def _make_render_body_stubs() -> tuple[list[DummyTabs], list[dict[str, Any]], SimpleNamespace]:
    """Return (tabs_created, tab_panels_calls, fake_app) factories for render_body() patching."""
    tabs_created: list[DummyTabs] = []
    tab_panels_calls: list[dict[str, Any]] = []
    fake_app = SimpleNamespace(storage=SimpleNamespace(user={"input_file_path": ""}))
    return tabs_created, tab_panels_calls, fake_app


def _make_tabs_factory(tabs_created: list[DummyTabs]) -> Any:
    """Return a ui.tabs side_effect that appends each created tab container to tabs_created."""

    def factory(on_change: Any = None) -> DummyTabs:
        tabs = DummyTabs(on_change=on_change)
        tabs_created.append(tabs)
        return tabs

    return factory


def _make_tab_panels_factory(tab_panels_calls: list[dict[str, Any]]) -> Any:
    """Return a ui.tab_panels side_effect that records each call's kwargs."""

    def factory(*args: Any, **kwargs: Any) -> DummyContext:
        tab_panels_calls.append({"args": args, "kwargs": kwargs})
        return DummyContext()

    return factory


def _dummy_tab_factory(name: str, _label: str) -> DummyTab:
    """Simple ui.tab side_effect that returns a DummyTab."""
    return DummyTab(name)


@pytest.mark.parametrize("selected_tab", ["activities", "running"])
def test_render_body_initializes_tabs_from_state(
    monkeypatch: pytest.MonkeyPatch, selected_tab: str
) -> None:
    """render_body() should restore the previously selected tab from state, not force 'summary'."""
    tabs_created, tab_panels_calls, fake_app = _make_render_body_stubs()
    tab_panels_factory = _make_tab_panels_factory(tab_panels_calls)

    monkeypatch.setattr(state, "selected_main_tab", selected_tab)
    monkeypatch.setattr(state, "selected_running_tab", "statistics")

    with (
        patch("ui.layout.ui.row", return_value=DummyContext()),
        patch("ui.layout.ui.input", return_value=DummyComponent()),
        patch("ui.layout.ui.button", return_value=DummyComponent()),
        patch("ui.layout.ui.spinner", return_value=DummyComponent()),
        patch("ui.layout.ui.label", return_value=DummyComponent()),
        patch("ui.layout.app", fake_app),
        patch("ui.layout.ui.tabs", side_effect=_make_tabs_factory(tabs_created)),
        patch("ui.layout.ui.tab", side_effect=_dummy_tab_factory),
        patch("ui.layout.ui.tab_panels", side_effect=tab_panels_factory),
        patch("ui.layout.ui.tab_panel", return_value=DummyContext()),
        patch("ui.layout.stat_card"),
        patch("ui.layout.render_activity_graphs"),
        patch("ui.layout.render_trends_tab"),
        patch("ui.layout.render_health_data_tab"),
        patch("ui.layout.render_running_tab"),
        patch("ui.layout.render_performance_predictions_tab"),
        patch("ui.layout.render_workout_table"),
        patch("ui.layout.render_best_segments_tab"),
        patch("ui.layout.render_distance_range_selector"),
        patch("ui.layout.render_duration_range_selector"),
        patch("ui.layout._handle_running_tab_change") as running_change,
    ):
        layout.render_body()

    assert tabs_created
    assert tabs_created[0].value == selected_tab
    assert "best_segments" not in layout._MAIN_TABS
    assert "best_segments" in layout._RUNNING_TABS
    assert len(tabs_created) == 2
    assert tabs_created[1].value == "statistics"
    assert tab_panels_calls
    assert tab_panels_calls[0]["kwargs"].get("value") == selected_tab
    if selected_tab == "running":
        running_change.assert_called_once_with("statistics")
    else:
        running_change.assert_not_called()


def test_render_body_defaults_tabs_to_summary_when_state_empty(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """render_body() should default to 'summary' tab when state has no stored tab."""
    tabs_created, tab_panels_calls, fake_app = _make_render_body_stubs()
    tab_panels_factory = _make_tab_panels_factory(tab_panels_calls)

    monkeypatch.setattr(state, "selected_main_tab", "")

    with (
        patch("ui.layout.ui.row", return_value=DummyContext()),
        patch("ui.layout.ui.input", return_value=DummyComponent()),
        patch("ui.layout.ui.button", return_value=DummyComponent()),
        patch("ui.layout.ui.spinner", return_value=DummyComponent()),
        patch("ui.layout.ui.label", return_value=DummyComponent()),
        patch("ui.layout.app", fake_app),
        patch("ui.layout.ui.tabs", side_effect=_make_tabs_factory(tabs_created)),
        patch("ui.layout.ui.tab", side_effect=_dummy_tab_factory),
        patch("ui.layout.ui.tab_panels", side_effect=tab_panels_factory),
        patch("ui.layout.ui.tab_panel", return_value=DummyContext()),
        patch("ui.layout.stat_card"),
        patch("ui.layout.render_activity_graphs"),
        patch("ui.layout.render_trends_tab"),
        patch("ui.layout.render_health_data_tab"),
        patch("ui.layout.render_running_tab"),
        patch("ui.layout.render_performance_predictions_tab"),
        patch("ui.layout.render_workout_table"),
        patch("ui.layout.render_best_segments_tab"),
        patch("ui.layout.render_distance_range_selector"),
        patch("ui.layout.render_duration_range_selector"),
    ):
        layout.render_body()

    assert tabs_created
    assert tabs_created[0].value == "summary"
    assert "best_segments" not in layout._MAIN_TABS
    assert "best_segments" in layout._RUNNING_TABS
    assert tab_panels_calls
    assert tab_panels_calls[0]["kwargs"].get("value") == "summary"
