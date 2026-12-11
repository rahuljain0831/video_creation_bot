"""Instagram Reel upload: bytes go straight to Meta (resumable), no temp host. No network."""
import json

import pytest

from pipeline import instagram_upload as ig


@pytest.fixture
def creds(tmp_path):
    p = tmp_path / "ig.json"
    p.write_text(json.dumps({"access_token": "tok", "ig_user_id": "123",
                             "app_id": "a", "app_secret": "s"}))
    return p


class Resp:
    def __init__(self, body):
        self.body = body
    def raise_for_status(self): pass
    def json(self): return self.body


def test_resumable_container_has_no_video_url(monkeypatch):
    sent = {}
    def fake_post(url, data=None, timeout=None):
        sent.update(url=url, **data)
        return Resp({"id": "c9", "uri": "https://rupload.facebook.com/ig-api-upload/v21.0/c9"})
    monkeypatch.setattr(ig.requests, "post", fake_post)

    cid, uri = ig._create_resumable_reel_container("123", "tok", caption="hi")
    assert (cid, uri) == ("c9", "https://rupload.facebook.com/ig-api-upload/v21.0/c9")
    assert sent["upload_type"] == "resumable" and sent["media_type"] == "REELS"
    assert "video_url" not in sent


def test_send_video_bytes_posts_the_whole_file(monkeypatch, tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"0123456789")
    got = {}
    def fake_post(url, headers=None, data=None, timeout=None):
        got.update(url=url, headers=headers, data=data)
        return Resp({"success": True})
    monkeypatch.setattr(ig.requests, "post", fake_post)

    ig._send_video_bytes("https://rupload/x", video, "tok")
    assert got["url"] == "https://rupload/x"
    assert got["headers"]["Authorization"] == "OAuth tok"
    assert got["headers"]["offset"] == "0" and got["headers"]["file_size"] == "10"
    assert got["data"] == b"0123456789"


def test_send_video_bytes_raises_when_meta_says_no(monkeypatch, tmp_path):
    video = tmp_path / "v.mp4"
    video.write_bytes(b"x")
    monkeypatch.setattr(ig.requests, "post", lambda *a, **k: Resp({"success": False}))
    with pytest.raises(RuntimeError):
        ig._send_video_bytes("https://rupload/x", video, "tok")


def test_upload_reel_never_touches_a_temp_host(monkeypatch, tmp_path, creds):
    video = tmp_path / "r.mp4"
    video.write_bytes(b"vid")
    monkeypatch.setattr(ig, "_upload_to_temp_host",
                        lambda *a, **k: pytest.fail("temp host must not be used for Reels"))
    calls = []
    monkeypatch.setattr(ig, "_create_resumable_reel_container",
                        lambda ig_user_id, access_token, caption, share_to_feed=True:
                        (calls.append(("create", caption)), ("c1", "https://up/c1"))[1])
    monkeypatch.setattr(ig, "_send_video_bytes", lambda uri, path, tok: calls.append(("send", uri)))
    monkeypatch.setattr(ig, "_poll_container_status", lambda *a: "FINISHED")
    monkeypatch.setattr(ig, "_publish_container", lambda *a: "media-1")

    assert ig.upload_reel(video, "cap", ["eyes"], credentials_file=creds) == "media-1"
    assert calls == [("create", "cap\n\n#eyes"), ("send", "https://up/c1")]


def test_upload_reel_with_a_given_url_keeps_the_url_path(monkeypatch, tmp_path, creds):
    video = tmp_path / "r.mp4"
    video.write_bytes(b"vid")
    seen = {}
    monkeypatch.setattr(ig, "_create_media_container",
                        lambda **kw: (seen.update(kw), "c2")[1])
    monkeypatch.setattr(ig, "_poll_container_status", lambda *a: "FINISHED")
    monkeypatch.setattr(ig, "_publish_container", lambda *a: "media-2")

    assert ig.upload_reel(video, "c", credentials_file=creds, video_url="https://x/v.mp4") == "media-2"
    assert seen["video_url"] == "https://x/v.mp4"
