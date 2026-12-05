"""Handoff limit semantics: 0 / missing = unlimited, positive = cap."""

from pathlib import Path

from cmdai.core.handoffs import (
    handoff_allowed,
    normalize_handoff_limit,
    resolve_handoff_limit,
)
from cmdai.core.settings import DEFAULT_CONFIG

_REPO = Path(__file__).resolve().parents[1]


def test_zero_means_unlimited():
    # 0 is not "999" or any other cap: the count is irrelevant when unlimited.
    assert handoff_allowed(0, 0) is True
    assert handoff_allowed(10**9, 0) is True
    assert resolve_handoff_limit({}, {"max_handoffs": 0}) == 0


def test_missing_value_means_unlimited():
    assert resolve_handoff_limit({}, {}) == 0
    assert handoff_allowed(10**9, resolve_handoff_limit({}, {}))


def test_positive_limit_blocks_at_the_limit():
    assert handoff_allowed(0, 4) is True
    assert handoff_allowed(3, 4) is True
    assert handoff_allowed(4, 4) is False
    assert handoff_allowed(5, 4) is False


def test_global_config_is_authoritative():
    # Settings edits orchestrator.max_handoffs, so a preset's stale value must
    # not silently override it.
    assert resolve_handoff_limit({"max_handoffs": 2}, {"max_handoffs": 8}) == 8


def test_preset_is_used_when_global_is_missing():
    assert resolve_handoff_limit({"max_handoffs": 3}, {}) == 3


def test_invalid_and_negative_values_are_unlimited():
    assert normalize_handoff_limit("abc") == 0
    assert normalize_handoff_limit(None) == 0
    assert normalize_handoff_limit(-3) == 0


def test_default_config_is_unlimited():
    assert DEFAULT_CONFIG["orchestrator"]["max_handoffs"] == 0


def test_settings_modal_exposes_the_limit():
    source = (_REPO / "src" / "cmdai" / "tui" / "modals" / "settings.py").read_text(
        encoding="utf-8"
    )
    assert '"orch_handoffs"' in source
    assert "Orchestrator Max Handoffs" in source
    # 0 must be offered and shown as unlimited.
    assert "[0, 1, 2, 3, 4, 6, 8, 12]" in source
    assert "unlimited" in source


def test_worker_uses_the_shared_helper():
    source = (_REPO / "src" / "cmdai" / "tui" / "app_parts" / "worker_mixin.py").read_text(
        encoding="utf-8"
    )
    assert "_handoff_allowed()" in source
    assert "orch_handoff_count < orch_max_handoffs" not in source


def test_settings_exposes_the_handoff_cycle():
    from cmdai.tui.modals.settings import SettingsModal

    modal = SettingsModal(initial_tab="session")
    items = {item["id"]: item for item in modal._build_catalog()}
    item = items["orch_handoffs"]
    assert item["label"] == "Orchestrator Max Handoffs"
    assert item["kind"] == "cycle"
    assert "0 = unlimited" in item["desc"]
    assert modal._cycle_list([0, 1, 2, 3, 4, 6, 8, 12], 0, 1) == 1
    assert modal._cycle_list([0, 1, 2, 3, 4, 6, 8, 12], 12, 1) == 0


def test_settings_rebuild_uses_unique_widget_ids():
    # Fixed IDs on rebuilt widgets crashed the modal with DuplicateIds while
    # Textual was still pruning the previous copy.
    source = (_REPO / "src" / "cmdai" / "tui" / "modals" / "settings.py").read_text(
        encoding="utf-8"
    )
    assert 'id="perm-mode-bar"' not in source
    assert 'id=f"perm-mode-bar-{tok}"' in source

