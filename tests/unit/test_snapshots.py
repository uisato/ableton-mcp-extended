"""Unit tests for session snapshots (module and MCP tools)."""
import copy
import os
import sys
import tempfile
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

_mock_mcp_module = MagicMock()
_mock_fastmcp = MagicMock()
_mock_fastmcp.FastMCP.return_value.tool.return_value = lambda fn: fn
sys.modules['mcp'] = _mock_mcp_module
sys.modules['mcp.server'] = MagicMock()
sys.modules['mcp.server.fastmcp'] = _mock_fastmcp

sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..', '..'))

from MCP_Server import snapshots as snaps
from MCP_Server.server import (
    save_snapshot,
    list_snapshots,
    compare_snapshot,
    restore_snapshot,
)

NOW = datetime(2026, 11, 27, 22, 30, 5)


def _param(index, name, value, display=None, enabled=True):
    return {"index": index, "name": name, "value": value,
            "display_value": display or str(value), "is_enabled": enabled}


def _state(volume=0.85, delay_mix=0.5, track_name="DFAM_Kick_Dry", tempo=120.0):
    return {
        "session": {"tempo": tempo, "signature_numerator": 4, "signature_denominator": 4,
                    "file_path": "/Users/j/Music/Ableton/my_song Project/my_song.als",
                    "master_track": {"name": "Master", "volume": 0.85, "panning": 0.0}},
        "tracks": [
            {"index": 0, "track_number": 1, "name": track_name, "is_return_track": False,
             "mute": False, "solo": False, "arm": False, "volume": volume, "panning": 0.0,
             "devices": [{"index": 0, "name": "EchoBoy", "class_name": "PluginDevice",
                          "parameters": [_param(0, "Device On", 1.0, "On"),
                                         _param(3, "Mix", delay_mix, "{0:.1f} %".format(delay_mix * 100))]}]},
            {"index": 1, "track_number": 2, "name": "A-Reverb", "is_return_track": True,
             "mute": False, "solo": False, "arm": None, "volume": 0.7, "panning": 0.0, "devices": []},
        ],
        "cue_points": [],
    }


def _snapshot_from(state, label="before"):
    return snaps.build_snapshot(label, "", state["session"], state["tracks"], state["cue_points"], now=NOW)


class TestNamingAndFolders:
    def test_slugify_is_snake_case_without_specials(self):
        assert snaps.slugify_label("Pre Mix #2 (DFAM)!") == "Pre_Mix_2_DFAM"
        assert snaps.slugify_label("   ") == "snapshot"

    def test_filename_has_timestamp_and_label(self):
        assert snaps.snapshot_filename("pre mix", NOW) == "20261127_223005_pre_mix.json"

    def test_snapshots_sit_next_to_the_saved_set(self):
        d = snaps.snapshot_dir_for("/Users/j/Music/Ableton/my_song Project/my_song.als")
        assert d == Path("/Users/j/Music/Ableton/my_song Project/snapshots")

    def test_unsaved_set_uses_fallback_folder(self):
        d = snaps.snapshot_dir_for("", fallback_root=Path("/tmp/central"))
        assert d == Path("/tmp/central/_unsaved")


class TestStorage:
    def test_write_load_roundtrip_and_never_overwrites(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = _snapshot_from(_state())
            first = snaps.write_snapshot(Path(tmp) / "snapshots", data, "before", now=NOW)
            second = snaps.write_snapshot(Path(tmp) / "snapshots", data, "before", now=NOW)
            assert first != second and first.exists() and second.exists()
            assert snaps.load_snapshot(first)["tracks"][0]["name"] == "DFAM_Kick_Dry"
            assert not list((Path(tmp) / "snapshots").glob("*.tmp"))

    def test_find_snapshot_latest_substring_and_ambiguity(self):
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            snaps.write_snapshot(d, _snapshot_from(_state()), "alpha", now=NOW)
            snaps.write_snapshot(d, _snapshot_from(_state()), "alpha_two", now=datetime(2026, 11, 27, 23, 0, 0))
            assert snaps.find_snapshot(d, "latest").name.endswith("alpha_two.json")
            assert snaps.find_snapshot(d, "alpha_two").name.endswith("alpha_two.json")
            try:
                snaps.find_snapshot(d, "alpha")
                raise AssertionError("expected ambiguity error")
            except ValueError as e:
                assert "several" in str(e)

    def test_find_snapshot_empty_folder(self):
        with tempfile.TemporaryDirectory() as tmp:
            try:
                snaps.find_snapshot(Path(tmp), "latest")
                raise AssertionError("expected FileNotFoundError")
            except FileNotFoundError:
                pass


class TestDiffAndRestorePlan:
    def test_no_differences(self):
        s = _state()
        assert snaps.diff_state(_snapshot_from(s), copy.deepcopy(s)) == []

    def test_diff_reports_volume_param_name_and_tempo(self):
        old = _snapshot_from(_state())
        new = _state(volume=0.6, delay_mix=0.8, track_name="DFAM_Kick_Wet", tempo=128.0)
        text = "\n".join(snaps.diff_state(old, new))
        assert "tempo: 120.0 -> 128.0" in text
        assert "renamed to 'DFAM_Kick_Wet'" in text
        assert "volume 0.850 -> 0.600" in text
        assert "Mix 50.0 % -> 80.0 %" in text

    def test_return_prefix_does_not_cause_false_differences(self):
        old = _snapshot_from(_state())
        cur = _state()
        cur["tracks"][1]["name"] = "B-Reverb"  # Live re-lettered the return
        assert snaps.diff_state(old, cur) == []

    def test_restore_plan_lists_only_changed_values(self):
        snap = _snapshot_from(_state())
        cur = _state(volume=0.6, delay_mix=0.8, track_name="DFAM_Kick_Wet")
        ops, skipped = snaps.plan_restore(snap, cur)
        kinds = sorted(o["op"] for o in ops)
        assert kinds == ["set_device_parameter", "set_track_name", "set_track_volume"]
        param = [o for o in ops if o["op"] == "set_device_parameter"][0]
        assert (param["track_number"], param["device_number"], param["parameter_index"]) == (1, 1, 3)
        assert param["value"] == 0.5
        assert skipped == []

    def test_restore_skips_return_rename_mute_and_changed_chains(self):
        snap = _snapshot_from(_state())
        cur = _state()
        cur["tracks"][0]["mute"] = True
        cur["tracks"][0]["devices"].append({"index": 1, "name": "Pro-Q 4", "class_name": "PluginDevice", "parameters": []})
        ops, skipped = snaps.plan_restore(snap, cur)
        text = "\n".join(skipped)
        assert "mute differs" in text
        assert "device chain differs" in text
        assert ops == []

    def test_restore_ignores_disabled_parameters(self):
        snap = _snapshot_from(_state())
        cur = _state(delay_mix=0.9)
        cur["tracks"][0]["devices"][0]["parameters"][1]["is_enabled"] = False
        ops, _ = snaps.plan_restore(snap, cur)
        assert ops == []


def _fake_live(state):
    """send_command stub that serves `state` and records writes."""
    calls = []

    def send(command, params=None):
        params = params or {}
        calls.append((command, params))
        if command == "get_session_info":
            return {**state["session"], "track_count": 1, "return_track_count": 1}
        if command == "get_track_info":
            t = state["tracks"][params["track_index"]]
            return {**{k: v for k, v in t.items() if k != "devices"},
                    "devices": [{"index": d["index"], "name": d["name"], "class_name": d["class_name"], "type": "plugin"}
                                for d in t["devices"]]}
        if command == "get_device_parameters":
            d = state["tracks"][params["track_index"]]["devices"][params["device_index"]]
            return {"device_name": d["name"], "parameters": d["parameters"]}
        if command == "get_cue_points":
            return {"cue_points": state["cue_points"]}
        if command in ("set_track_name", "set_track_volume", "set_track_panning", "set_device_parameter"):
            return {"ok": True}
        raise AssertionError("Unexpected command: {0}".format(command))

    conn = MagicMock()
    conn.send_command.side_effect = send
    return conn, calls


class TestSnapshotTools:
    def _with_set_in(self, tmp, state):
        state["session"]["file_path"] = str(Path(tmp) / "my_song Project" / "my_song.als")
        return state

    @patch('MCP_Server.server.get_ableton_connection')
    def test_save_writes_next_to_set_and_reports_counts(self, mock_conn):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._with_set_in(tmp, _state())
            mock_conn.return_value, _ = _fake_live(state)
            result = save_snapshot(MagicMock(), label="pre mix", note="before bus comp")
            folder = Path(tmp) / "my_song Project" / "snapshots"
            files = list(folder.glob("*_pre_mix.json"))
            assert len(files) == 1
            assert "2 tracks, 1 devices, 2 parameters" in result
            assert "next to your set" in result
            assert snaps.load_snapshot(files[0])["note"] == "before bus comp"

    @patch('MCP_Server.server.get_ableton_connection')
    def test_list_then_compare_reports_changes(self, mock_conn):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._with_set_in(tmp, _state())
            mock_conn.return_value, _ = _fake_live(state)
            save_snapshot(MagicMock(), label="base")
            assert "_base.json" in list_snapshots(MagicMock())
            state["tracks"][0]["volume"] = 0.5
            result = compare_snapshot(MagicMock(), name="latest")
            assert "volume 0.850 -> 0.500" in result

    @patch('MCP_Server.server.get_ableton_connection')
    def test_restore_is_dry_run_by_default(self, mock_conn):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._with_set_in(tmp, _state())
            mock_conn.return_value, calls = _fake_live(state)
            save_snapshot(MagicMock(), label="base")
            state["tracks"][0]["volume"] = 0.5
            calls.clear()
            result = restore_snapshot(MagicMock(), name="latest")
            assert "DRY RUN" in result and "volume 0.500 -> 0.850" in result
            assert not [c for c in calls if c[0].startswith("set_")]

    @patch('MCP_Server.server.get_ableton_connection')
    def test_restore_apply_sets_zero_based_indexes(self, mock_conn):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._with_set_in(tmp, _state())
            mock_conn.return_value, calls = _fake_live(state)
            save_snapshot(MagicMock(), label="base")
            state["tracks"][0]["volume"] = 0.5
            state["tracks"][0]["devices"][0]["parameters"][1]["value"] = 0.9
            calls.clear()
            result = restore_snapshot(MagicMock(), name="latest", apply=True)
            assert "Applied 2 of 2" in result
            writes = {c[0]: c[1] for c in calls if c[0].startswith("set_")}
            assert writes["set_track_volume"] == {"track_index": 0, "volume": 0.85}
            assert writes["set_device_parameter"]["track_index"] == 0
            assert writes["set_device_parameter"]["device_index"] == 0
            assert writes["set_device_parameter"]["parameter_index"] == 3
            assert writes["set_device_parameter"]["value"] == 0.5

    @patch('MCP_Server.server.get_ableton_connection')
    def test_list_with_no_snapshots(self, mock_conn):
        with tempfile.TemporaryDirectory() as tmp:
            state = self._with_set_in(tmp, _state())
            mock_conn.return_value, _ = _fake_live(state)
            assert "No snapshots yet" in list_snapshots(MagicMock())
