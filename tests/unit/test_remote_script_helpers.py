"""Unit tests for AbletonMCP Remote Script helpers."""

import os
import sys
import types
from unittest.mock import MagicMock


class _StubControlSurface:
    def __init__(self, c_instance):
        pass

    def log_message(self, msg):
        pass


_framework = types.ModuleType("_Framework")
_cs_module = types.ModuleType("_Framework.ControlSurface")
_cs_module.ControlSurface = _StubControlSurface
sys.modules.setdefault("_Framework", _framework)
sys.modules.setdefault("_Framework.ControlSurface", _cs_module)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", ".."))

from AbletonMCP_Remote_Script import AbletonMCP  # noqa: E402


class _NormalTrack:
    is_foldable = False

    def __init__(self, name="Track", arm=False, has_midi_input=True,
                 has_audio_input=False, arrangement_clips=None):
        self.name = name
        self.arm = arm
        self.mute = False
        self.solo = False
        self.has_midi_input = has_midi_input
        self.has_audio_input = has_audio_input
        self.clip_slots = []
        self.devices = []
        self.arrangement_clips = list(arrangement_clips or [])
        self.mixer_device = MagicMock()
        self.mixer_device.volume.value = 0.85
        self.mixer_device.panning.value = 0.0


class _GroupTrack:
    is_foldable = True

    def __init__(self, name="Mix Bus"):
        self.name = name
        self.mute = False
        self.solo = False
        self.has_midi_input = False
        self.has_audio_input = False
        self.clip_slots = []
        self.devices = []
        self.mixer_device = MagicMock()
        self.mixer_device.volume.value = 0.85
        self.mixer_device.panning.value = 0.0

    @property
    def arm(self):
        raise RuntimeError("Master and Return Tracks have no 'Arm' state!")

    @property
    def arrangement_clips(self):
        raise RuntimeError(
            "Master, Group and Return Tracks have no arrangement clips")


class _ReturnTrack:
    is_foldable = False

    def __init__(self, name="A-Reverb", devices=()):
        self.name = name
        self.mute = False
        self.solo = False
        self.devices = list(devices)
        self.mixer_device = MagicMock()
        self.mixer_device.volume.value = 0.85
        self.mixer_device.panning.value = 0.0

    @property
    def arm(self):
        raise RuntimeError("Master and Return Tracks have no 'Arm' state!")

    @property
    def clip_slots(self):
        raise RuntimeError("return track clip_slots must not be read")


def _make_script(tracks=(), return_tracks=()):
    script = AbletonMCP.__new__(AbletonMCP)
    script._song = MagicMock()
    script._song.tracks = list(tracks)
    script._song.return_tracks = list(return_tracks)
    script._song.master_track = MagicMock()
    return script


class TestGetTrackInfoOnGroupTrack:
    def test_returns_info_without_raising(self):
        script = _make_script([_GroupTrack("Mix Bus")])

        result = script._get_track_info(0)

        assert result["name"] == "Mix Bus"
        assert result["is_group_track"] is True
        assert result["arm"] is None

    def test_normal_track_still_reports_arm(self):
        script = _make_script([_NormalTrack("Synth", arm=True)])

        result = script._get_track_info(0)

        assert result["arm"] is True
        assert result["is_group_track"] is False


class TestGetTrackInfoOnReturnTrack:
    def test_return_track_resolved_after_session_tracks(self):
        device = MagicMock()
        device.name = "Reverb"
        device.class_name = "Reverb"
        script = _make_script(
            [_NormalTrack("Synth")],
            [_ReturnTrack("A-Reverb", devices=[device]), _ReturnTrack("B-Delay")],
        )
        script._get_device_type = MagicMock(return_value="audio_effect")

        result = script._get_track_info(1)

        assert result["name"] == "A-Reverb"
        assert result["index"] == 1
        assert result["track_number"] == 2
        assert result["is_return_track"] is True
        assert result["clip_slots"] == []
        assert result["arm"] is None
        assert [d["name"] for d in result["devices"]] == ["Reverb"]
        assert script._get_track_info(2)["name"] == "B-Delay"

    def test_session_track_keeps_fields_and_adds_track_number(self):
        script = _make_script([_NormalTrack("Synth")], [_ReturnTrack()])

        result = script._get_track_info(0)

        assert result["index"] == 0
        assert result["track_number"] == 1
        assert "is_return_track" not in result
        assert result["is_midi_track"] is True

    def test_index_past_return_tracks_raises(self):
        script = _make_script([_NormalTrack("Synth")], [_ReturnTrack()])
        script.log_message = MagicMock()

        try:
            script._get_track_info(2)
        except IndexError:
            pass
        else:
            raise AssertionError("expected IndexError")


class TestTrackVolumeDisplay:
    def _volume_track(self):
        track = _NormalTrack("Bass")
        vol = MagicMock()
        vol.value = 0.7
        vol.min = 0.0
        vol.max = 1.0
        vol.__str__ = lambda self: "-3.2 dB"
        track.mixer_device.volume = vol
        return track

    def test_get_track_volume_returns_live_display_string(self):
        script = _make_script([self._volume_track()])

        result = script._get_track_volume(0)

        assert result["volume"] == 0.7
        assert result["volume_display"] == "-3.2 dB"

    def test_set_track_volume_returns_live_display_string(self):
        script = _make_script([self._volume_track()])

        result = script._set_track_volume(0, 0.7)

        assert result["volume_display"] == "-3.2 dB"


class TestLoadBrowserItemReportsDevices:
    def _script_with_track(self, track, appended_names):
        script = _make_script([track])
        browser = MagicMock()

        def _load(item):
            for name in appended_names:
                dev = MagicMock()
                dev.name = name
                track.devices.append(dev)

        browser.load_item.side_effect = _load
        app = MagicMock()
        app.browser = browser
        script.application = MagicMock(return_value=app)
        item = MagicMock()
        item.name = "Wavetable"
        script._find_browser_item_by_uri = MagicMock(return_value=item)
        return script

    def test_reports_new_and_all_device_names(self):
        track = _NormalTrack("Synth")
        eq = MagicMock()
        eq.name = "EQ Eight"
        track.devices.append(eq)
        script = self._script_with_track(track, ["Wavetable"])

        result = script._load_browser_item(0, "query:Synths#Wavetable")

        assert result["loaded"] is True
        assert result["new_devices"] == ["Wavetable"]
        assert result["devices_after"] == ["EQ Eight", "Wavetable"]

    def test_duplicate_device_name_still_counts_as_new(self):
        track = _NormalTrack("Synth")
        eq = MagicMock()
        eq.name = "EQ Eight"
        track.devices.append(eq)
        script = self._script_with_track(track, ["EQ Eight"])

        result = script._load_browser_item(0, "uri")

        assert result["new_devices"] == ["EQ Eight"]
        assert result["devices_after"] == ["EQ Eight", "EQ Eight"]


class TestGetArrangementInfoSkipsGroupTracks:
    def test_all_tracks_skips_group(self):
        normal = _NormalTrack("Drums")
        group = _GroupTrack("Mix Bus")
        script = _make_script([group, normal])

        result = script._get_arrangement_info(-1)

        names = [t["name"] for t in result["tracks"]]
        assert names == ["Drums"]

    def test_explicit_group_returns_empty_clips(self):
        script = _make_script([_GroupTrack("Mix Bus")])

        result = script._get_arrangement_info(0)

        assert len(result["tracks"]) == 1
        assert result["tracks"][0]["arrangement_clips"] == []
        assert result["tracks"][0]["is_group_track"] is True

    def test_normal_track_unaffected(self):
        script = _make_script([_NormalTrack("Drums")])

        result = script._get_arrangement_info(0)

        assert result["tracks"][0]["name"] == "Drums"
        assert result["tracks"][0]["is_group_track"] is False


class TestCreateCuePointAssignsName:
    @staticmethod
    def _wire_toggle(script, returned_cue):
        script._song.cue_points = ()

        def toggle():
            script._song.cue_points = (returned_cue,)

        script._song.set_or_delete_cue.side_effect = toggle

    def test_assigns_name_to_created_cue(self):
        script = _make_script()
        cue = MagicMock()
        cue.time = 16.0
        cue.name = ""
        self._wire_toggle(script, cue)

        script._create_cue_point(time=16.0, name="Drop")

        assert cue.name == "Drop"

    def test_blank_name_does_not_overwrite(self):
        script = _make_script()
        cue = MagicMock()
        cue.time = 16.0
        cue.name = "1.1.1"
        self._wire_toggle(script, cue)

        script._create_cue_point(time=16.0, name="")

        assert cue.name == "1.1.1"


class TestGetDeviceParameterDisplay:
    def _script(self):
        param = MagicMock()
        param.name = "HF Gain"
        param.__str__ = lambda self: "10.0 dB"
        other = MagicMock()
        other.name = "LF Gain"
        other.__str__ = lambda self: "0.0 dB"
        device = MagicMock()
        device.name = "EQ"
        device.parameters = [other, param]
        track = _NormalTrack("Synth")
        track.devices = [device]
        return _make_script([track]), param

    def test_returns_current_display_string_by_name(self):
        script, _ = self._script()

        result = script._get_device_parameter_display(0, 0, None, "HF Gain", None)

        assert result == {"parameter_name": "HF Gain", "display_value": "10.0 dB"}

    def test_returns_current_display_string_by_index(self):
        script, _ = self._script()

        result = script._get_device_parameter_display(0, 0, None, None, 1)

        assert result["display_value"] == "10.0 dB"

    def test_does_not_write_the_parameter(self):
        script, param = self._script()
        param.value = 0.25

        script._get_device_parameter_display(0, 0, None, "HF Gain", None)

        assert param.value == 0.25

    def test_command_is_routed_by_process_command(self):
        script, _ = self._script()
        script.log_message = lambda msg: None

        response = script._process_command({
            "type": "get_device_parameter_display",
            "params": {"track_index": 0, "device_index": 0,
                       "chain_index": None, "parameter_index": 1},
        })

        assert response["status"] == "success"
        assert response["result"]["display_value"] == "10.0 dB"
