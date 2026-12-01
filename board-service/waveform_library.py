"""Flat-file storage for named custom ASG waveforms uploaded via CSV
(modules/asg.py's POST /api/asg/waveforms) - one JSON file per waveform
under asg_waveforms/, same "no DB, atomic temp-file + os.replace" pattern
as persistence.py. Deliberately separate from modules/asg.py: this module
knows nothing about FastAPI/hardware, just id -> {name, samples} storage,
so it's easy to unit-test and reuse if another module ever wants a named-
blob library of its own.
"""
import json
import os
import uuid

LIBRARY_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "asg_waveforms")


def _path(waveform_id):
    return os.path.join(LIBRARY_DIR, f"{waveform_id}.json")


def list_waveforms():
    """Summaries only (id/name/length) - not the full sample arrays, which
    the GUI's waveform-manager dropdown/list doesn't need until a specific
    one is opened or loaded."""
    if not os.path.isdir(LIBRARY_DIR):
        return []
    result = []
    for fname in sorted(os.listdir(LIBRARY_DIR)):
        if not fname.endswith(".json"):
            continue
        with open(os.path.join(LIBRARY_DIR, fname)) as f:
            data = json.load(f)
        result.append({"id": data["id"], "name": data["name"], "length": len(data["samples"])})
    return result


def get_waveform(waveform_id):
    """None if not found - callers turn that into a 404, not an exception
    here (this module has no HTTP concept)."""
    path = _path(waveform_id)
    if not os.path.isfile(path):
        return None
    with open(path) as f:
        return json.load(f)


def save_waveform(name, samples):
    os.makedirs(LIBRARY_DIR, exist_ok=True)
    waveform_id = uuid.uuid4().hex
    data = {"id": waveform_id, "name": name, "samples": samples}
    tmp_path = _path(waveform_id) + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(data, f)
    os.replace(tmp_path, _path(waveform_id))
    return data


def delete_waveform(waveform_id):
    path = _path(waveform_id)
    if not os.path.isfile(path):
        return False
    os.remove(path)
    return True
