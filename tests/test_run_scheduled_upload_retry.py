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


def test_requeue_rewrites_manifest_in_place_and_moves_files(monkeypatch):
    """The CI service account cannot create Drive files, so requeue must update in place."""
    import pipeline.drive_storage as ds
    from datetime import datetime
    monkeypatch.setattr(rsu, "_find_manifest",
                        lambda svc, sid: ({"schedule_id": sid, "drive_file_id": "vid",
                                           "scheduled_at": "old", "retry_count": 3}, "man", "failed"))
    monkeypatch.setattr(ds, "upload_to_drive", lambda *a, **k: pytest.fail("must not create files"))
    updated, moves = [], []

    class Files:
        def update(self, fileId, media_body):
            updated.append((fileId, json.loads(open(media_body._filename).read())))
            return type("R", (), {"execute": lambda self: {}})()

    service = type("S", (), {"files": lambda self: Files()})()
    monkeypatch.setattr(ds, "move_drive_file", lambda fid, dest: moves.append((fid, dest)))

    assert rsu._requeue(service, 598, datetime(2026, 12, 11, 15, 30))
    fid, manifest = updated[0]
    assert fid == "man"
    assert manifest["scheduled_at"] == "2026-12-11 15:30:00" and manifest["retry_count"] == 0
    assert moves == [("vid", "pending"), ("man", "pending")]


def test_requeue_mode_parses_list(monkeypatch):
    import pipeline.drive_storage as ds
    monkeypatch.setattr(ds, "_build_service", lambda: None)
    monkeypatch.setattr(rsu, "_load_state_db", lambda s: (None, None, None))
    seen = []
    monkeypatch.setattr(rsu, "_requeue", lambda svc, sid, when: seen.append((sid, when.hour)) or True)
    monkeypatch.setattr(sys, "argv", ["x", "598@2026-12-11T15:30,600@2026-12-12T15:30"])
    with pytest.raises(SystemExit) as exit_:
        rsu.main()
    assert exit_.value.code == 0 and seen == [(598, 15), (600, 15)]
