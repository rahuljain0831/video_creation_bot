"""An explicit schedule_id also finds its manifest in Drive failed/ (manual retry). No network."""
import json
import sys

import pytest

from scripts import run_scheduled_upload as rsu


def test_explicit_schedule_id_is_found_in_failed(monkeypatch):
    listings = {
        "PENDING": [{"id": "p1", "name": "999_schedule.json"}],
        "FAILED": [{"id": "f1", "name": "610_schedule.json"}],
    }
    manifests = {"p1": {"schedule_id": 999}, "f1": {"schedule_id": 610, "platform": "instagram"}}

    class Files:
        def list(self, q, **kw):
            folder = "PENDING" if "'PENDING'" in q else "FAILED"
            return type("R", (), {"execute": lambda self: {"files": listings[folder]}})()

    service = type("S", (), {"files": lambda self: Files()})()
    import pipeline.drive_storage as ds
    monkeypatch.setattr(ds, "_build_service", lambda: service)
    monkeypatch.setattr(ds, "_get_subfolder", lambda name: name.upper())
    monkeypatch.setattr(ds, "download_from_drive",
                        lambda fid, path: path.write_text(json.dumps(manifests[fid])))
    monkeypatch.setattr(rsu, "_load_state_db", lambda s: (None, None, None))
    seen = []
    monkeypatch.setattr(rsu, "process_schedule",
                        lambda data, drive_id, svc, conn: (seen.append((data["schedule_id"], drive_id)), True)[1])
    monkeypatch.setattr(sys, "argv", ["run_scheduled_upload.py", "610"])

    with pytest.raises(SystemExit) as exit_:
        rsu.main()
    assert exit_.value.code == 0
    assert seen == [(610, "f1")]
