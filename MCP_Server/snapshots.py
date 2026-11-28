"""Session snapshots: capture, store, compare and plan restores.

Pure Python with no Live dependency. The MCP server gathers state from Live
and hands it here; this module decides where files go, how they are named, and
what differs. Snapshots live in a ``snapshots/`` folder next to the saved
``.als`` set, falling back to a central folder when the set is unsaved.
"""
import json
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

SCHEMA_VERSION = 1
SNAPSHOT_DIR_NAME = "snapshots"
FALLBACK_ROOT = Path("~/Music/Ableton/mcp_snapshots").expanduser()
UNSAVED_SET_DIR = "_unsaved"
VALUE_TOLERANCE = 1e-3

# Live prefixes return-track names with "A-", "B-", ... and manages them itself.
_RETURN_PREFIX = re.compile(r"^[A-Z]-")


def strip_return_prefix(name: str) -> str:
    return _RETURN_PREFIX.sub("", name or "", count=1)


def slugify_label(label: str) -> str:
    """snake_case label, no spaces or special characters (studio naming rule)."""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", (label or "").strip()).strip("_")
    return cleaned or "snapshot"


def snapshot_dir_for(set_path: Optional[str], fallback_root: Optional[Path] = None) -> Path:
    """Folder for a set's snapshots: <set folder>/snapshots, else a central fallback."""
    if set_path:
        return Path(set_path).parent / SNAPSHOT_DIR_NAME
    root = Path(fallback_root) if fallback_root else FALLBACK_ROOT
    return root / UNSAVED_SET_DIR


def snapshot_filename(label: str, now: Optional[datetime] = None) -> str:
    stamp = (now or datetime.now()).strftime("%Y%m%d_%H%M%S")
    return "{0}_{1}.json".format(stamp, slugify_label(label))


def write_snapshot(directory: Path, data: Dict[str, Any], label: str,
                   now: Optional[datetime] = None) -> Path:
    """Write a snapshot atomically (temp file, then rename). Never overwrites."""
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    base = snapshot_filename(label, now)
    target = directory / base
    counter = 2
    while target.exists():
        target = directory / base.replace(".json", "_{0}.json".format(counter))
        counter += 1
    tmp = target.with_suffix(".json.tmp")
    with open(tmp, "w") as fh:
        json.dump(data, fh, indent=2, sort_keys=False)
        fh.write("\n")
    os.replace(str(tmp), str(target))
    return target


def list_snapshot_files(directory: Path) -> List[Path]:
    directory = Path(directory)
    if not directory.is_dir():
        return []
    return sorted(directory.glob("*.json"), key=lambda p: p.name)


def find_snapshot(directory: Path, name: str) -> Path:
    """Resolve 'latest', an exact file name, or a unique substring of one."""
    files = list_snapshot_files(directory)
    if not files:
        raise FileNotFoundError("No snapshots in {0}".format(directory))
    if not name or name.lower() == "latest":
        return files[-1]
    for f in files:
        if f.name == name or f.stem == name:
            return f
    matches = [f for f in files if name.lower() in f.name.lower()]
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise FileNotFoundError("No snapshot matching '{0}' in {1}".format(name, directory))
    raise ValueError("'{0}' matches several snapshots: {1}".format(
        name, ", ".join(f.name for f in matches[:6])))


def load_snapshot(path: Path) -> Dict[str, Any]:
    with open(path) as fh:
        data = json.load(fh)
    if data.get("schema_version") != SCHEMA_VERSION:
        raise ValueError("Unsupported snapshot schema: {0}".format(data.get("schema_version")))
    return data


def build_snapshot(label: str, note: str, session: Dict[str, Any],
                   tracks: List[Dict[str, Any]], cue_points: List[Dict[str, Any]],
                   now: Optional[datetime] = None) -> Dict[str, Any]:
    return {
        "schema_version": SCHEMA_VERSION,
        "label": label,
        "note": note,
        "created": (now or datetime.now()).isoformat(timespec="seconds"),
        "set_path": session.get("file_path") or "",
        "session": {
            "tempo": session.get("tempo"),
            "signature_numerator": session.get("signature_numerator"),
            "signature_denominator": session.get("signature_denominator"),
            "master_track": session.get("master_track"),
        },
        "tracks": tracks,
        "cue_points": cue_points,
        "not_captured": [
            "audio and clip contents", "automation", "routing", "track colors",
            "devices inside rack chains (rack macro values are captured)",
            "plugin internal state beyond exposed parameters",
        ],
    }


def _differs(a: Optional[float], b: Optional[float]) -> bool:
    if a is None or b is None:
        return a != b
    return abs(float(a) - float(b)) > VALUE_TOLERANCE


def _same_name(a: Dict[str, Any], b: Dict[str, Any]) -> bool:
    """Names agree; for return tracks Live's A-/B- letter prefix is ignored."""
    if a.get("is_return_track") or b.get("is_return_track"):
        return strip_return_prefix(a["name"]) == strip_return_prefix(b["name"])
    return a["name"] == b["name"]


def match_tracks(snap_tracks: List[Dict[str, Any]],
                 current: List[Dict[str, Any]]) -> List[Tuple[Dict[str, Any], Optional[Dict[str, Any]]]]:
    """Pair each snapshot track with a current track, or None.

    Passes, strictest first: same position and name; unique name; same position
    with a different name when the device chain is identical (a rename).
    """
    pairs: Dict[int, Dict[str, Any]] = {}
    used: set = set()

    def kind(t):
        return bool(t.get("is_return_track"))

    def free(t):
        return (kind(t), t["index"]) not in used

    for i, st in enumerate(snap_tracks):
        for ct in current:
            if kind(ct) == kind(st) and ct["index"] == st["index"] and free(ct) and _same_name(st, ct):
                pairs[i] = ct
                used.add((kind(ct), ct["index"]))
                break
    for i, st in enumerate(snap_tracks):
        if i in pairs:
            continue
        cands = [ct for ct in current if kind(ct) == kind(st) and free(ct) and _same_name(st, ct)]
        if len(cands) == 1:
            pairs[i] = cands[0]
            used.add((kind(cands[0]), cands[0]["index"]))
    for i, st in enumerate(snap_tracks):
        if i in pairs:
            continue
        for ct in current:
            if (kind(ct) == kind(st) and ct["index"] == st["index"] and free(ct)
                    and [_device_key(d) for d in st.get("devices", [])]
                    == [_device_key(d) for d in ct.get("devices", [])]):
                pairs[i] = ct
                used.add((kind(ct), ct["index"]))
                break
    return [(st, pairs.get(i)) for i, st in enumerate(snap_tracks)]


def diff_state(old: Dict[str, Any], new: Dict[str, Any]) -> List[str]:
    """Human-readable differences between two snapshot-shaped states."""
    lines: List[str] = []
    for key in ("tempo", "signature_numerator", "signature_denominator"):
        a, b = old["session"].get(key), new["session"].get(key)
        if a != b:
            lines.append("Session {0}: {1} -> {2}".format(key, a, b))

    old_tracks, new_tracks = old["tracks"], new["tracks"]
    matched_new = set()
    for ot, nt in match_tracks(old_tracks, new_tracks):
        label = "Track {0} '{1}'".format(ot.get("track_number", ot.get("index", 0) + 1), ot["name"])
        if nt is None:
            lines.append("{0}: missing in current session".format(label))
            continue
        matched_new.add((bool(nt.get("is_return_track")), nt["index"]))
        if not _same_name(ot, nt):
            lines.append("{0}: renamed to '{1}'".format(label, nt["name"]))
        for field, nice in (("volume", "volume"), ("panning", "pan")):
            if _differs(ot.get(field), nt.get(field)):
                lines.append("{0}: {1} {2:.3f} -> {3:.3f}".format(
                    label, nice, ot.get(field) or 0, nt.get(field) or 0))
        for field in ("mute", "solo", "arm"):
            if ot.get(field) != nt.get(field):
                lines.append("{0}: {1} {2} -> {3}".format(label, field, ot.get(field), nt.get(field)))
        lines.extend(_diff_devices(label, ot.get("devices", []), nt.get("devices", [])))
    for nt in new_tracks:
        if (bool(nt.get("is_return_track")), nt["index"]) not in matched_new:
            lines.append("Track {0} '{1}': not in snapshot".format(
                nt.get("track_number", nt["index"] + 1), nt["name"]))
    return lines


def _device_key(dev: Dict[str, Any]) -> Tuple[str, str]:
    return (dev.get("name", ""), dev.get("class_name", ""))


def _diff_devices(track_label: str, old_devs: List[Dict[str, Any]],
                  new_devs: List[Dict[str, Any]]) -> List[str]:
    lines: List[str] = []
    if [_device_key(d) for d in old_devs] != [_device_key(d) for d in new_devs]:
        lines.append("{0}: device chain changed ({1} -> {2})".format(
            track_label,
            ", ".join(d.get("name", "?") for d in old_devs) or "none",
            ", ".join(d.get("name", "?") for d in new_devs) or "none"))
        return lines
    for od, nd in zip(old_devs, new_devs):
        new_by_index = {p["index"]: p for p in nd.get("parameters", [])}
        for op in od.get("parameters", []):
            np_ = new_by_index.get(op["index"])
            if np_ is None or not _differs(op.get("value"), np_.get("value")):
                continue
            lines.append("{0} / {1}: {2} {3} -> {4}".format(
                track_label, od.get("name", "?"), op["name"],
                op.get("display_value", op.get("value")),
                np_.get("display_value", np_.get("value"))))
    return lines


def plan_restore(snapshot: Dict[str, Any], current: Dict[str, Any]) -> Tuple[List[Dict[str, Any]], List[str]]:
    """Operations that would bring the current session back to the snapshot.

    Only values the tools can set are planned: track names (session tracks),
    volume, pan, and device parameters. Returns (operations, skipped notes).
    Mute/solo/arm differences are reported as skipped; there is no setter.
    """
    ops: List[Dict[str, Any]] = []
    skipped: List[str] = []
    for st, ct in match_tracks(snapshot["tracks"], current["tracks"]):
        label = "Track '{0}'".format(st["name"])
        if ct is None:
            skipped.append("{0}: no matching track in the current session".format(label))
            continue
        tnum = ct["index"] + 1
        if not _same_name(st, ct):
            if st.get("is_return_track"):
                skipped.append("{0}: return track renamed; names are managed with Live's A-/B- prefix, not restored".format(label))
            else:
                ops.append({"op": "set_track_name", "track_number": tnum, "name": st["name"],
                            "describe": "{0}: rename '{1}' -> '{2}'".format(label, ct["name"], st["name"])})
        if _differs(st.get("volume"), ct.get("volume")):
            ops.append({"op": "set_track_volume", "track_number": tnum, "value": st["volume"],
                        "describe": "{0}: volume {1:.3f} -> {2:.3f}".format(label, ct["volume"], st["volume"])})
        if _differs(st.get("panning"), ct.get("panning")):
            ops.append({"op": "set_track_panning", "track_number": tnum, "value": st["panning"],
                        "describe": "{0}: pan {1:.3f} -> {2:.3f}".format(label, ct["panning"], st["panning"])})
        for field in ("mute", "solo", "arm"):
            if st.get(field) != ct.get(field):
                skipped.append("{0}: {1} differs ({2} -> {3}); no setter available".format(
                    label, field, ct.get(field), st.get(field)))
        sdevs, cdevs = st.get("devices", []), ct.get("devices", [])
        if [_device_key(d) for d in sdevs] != [_device_key(d) for d in cdevs]:
            skipped.append("{0}: device chain differs from the snapshot; plugin settings not restored".format(label))
            continue
        for sd, cd in zip(sdevs, cdevs):
            cur_by_index = {p["index"]: p for p in cd.get("parameters", [])}
            for sp in sd.get("parameters", []):
                cp = cur_by_index.get(sp["index"])
                if cp is None or not cp.get("is_enabled", True):
                    continue
                if _differs(sp.get("value"), cp.get("value")):
                    ops.append({
                        "op": "set_device_parameter", "track_number": tnum,
                        "device_number": sd["index"] + 1, "parameter_index": sp["index"],
                        "value": sp["value"],
                        "describe": "{0} / {1}: {2} {3} -> {4}".format(
                            label, sd.get("name", "?"), sp["name"],
                            cp.get("display_value", cp.get("value")),
                            sp.get("display_value", sp.get("value")))})
    return ops, skipped
