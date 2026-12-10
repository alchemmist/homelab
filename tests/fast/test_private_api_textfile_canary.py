import pytest

from tools.private_api_dns import textfile_canary as t


def test_publish_bounded_and_exclusive(tmp_path):
    token = "ab" * 16

    def during(seconds):
        assert seconds == 120
        (f,) = tmp_path.glob("*.prom")
        assert t.METRIC in f.read_text()
        with pytest.raises(FileExistsError):
            t.publish(tmp_path, token, lambda _: None)
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        t.publish(tmp_path, token, during)
    assert not list(tmp_path.iterdir())


def test_replacement_is_not_removed(tmp_path):
    def replace(_):
        (f,) = tmp_path.glob("*.prom")
        f.unlink()
        f.write_text("other")

    with pytest.raises(ValueError, match="REPLACED"):
        t.publish(tmp_path, "11" * 16, replace)
    assert next(tmp_path.iterdir()).read_text() == "other"
