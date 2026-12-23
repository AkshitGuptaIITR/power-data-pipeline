"""The demonstration must keep working, and must leave the real files alone."""

from conftest import SAMPLES
from demo import Demo


def test_demo_passes_every_check_and_can_be_repeated(tmp_path, capsys):
    before = {path: path.stat().st_mtime_ns for path in SAMPLES.rglob("*")}
    for _ in range(2):  # the second time starts fresh in the same folder
        assert Demo(tmp_path / "demo").play() == 0
    assert "FAILED" not in capsys.readouterr().out
    assert before == {path: path.stat().st_mtime_ns for path in SAMPLES.rglob("*")}
