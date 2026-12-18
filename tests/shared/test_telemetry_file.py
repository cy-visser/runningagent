"""load_analysis_file deletes tp-mcp's /tmp analysis JSON after reading it (and only that)."""

import json

from running_coach.shared.training_log import telemetry_file


def _write(path, lat=45.5):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"data": [{"time": 0, "HeartRate": 140, "PositionLat": lat, "PositionLong": -122.6}]}))
    return path


def test_analysis_file_in_tp_mcp_dir_is_deleted_after_loading(monkeypatch, tmp_path):
    monkeypatch.setattr(telemetry_file, "ANALYSIS_DATA_DIR", tmp_path / "tp-mcp" / "analysis")
    data_file = _write(tmp_path / "tp-mcp" / "analysis" / "123.json")

    series, start = telemetry_file.load_analysis_file(str(data_file))

    assert series == [{"time": 0, "HeartRate": 140}] and start == {"lat": 45.5, "lon": -122.6}
    assert not data_file.exists()
    assert telemetry_file.load_analysis_file(str(data_file)) == (None, None)  # missing file is fine


def test_files_outside_the_analysis_dir_are_never_deleted(monkeypatch, tmp_path):
    monkeypatch.setattr(telemetry_file, "ANALYSIS_DATA_DIR", tmp_path / "tp-mcp" / "analysis")
    other = _write(tmp_path / "elsewhere" / "123.json")
    sneaky = _write(tmp_path / "tp-mcp" / "analysis-other" / "1.json")
    (tmp_path / "tp-mcp" / "analysis").mkdir()

    assert telemetry_file.load_analysis_file(str(other))[0]
    assert telemetry_file.load_analysis_file(str(tmp_path / "tp-mcp" / "analysis" / ".." / "analysis-other" / "1.json"))[0]
    assert other.exists() and sneaky.exists()
