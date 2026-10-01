"""Portable jobs retain full chronology without whole-file text copies."""
from dataclasses import replace
from io import StringIO
import json
from pathlib import Path

import pytest

from five_axis_slicer.simulation.contracts import SourceLocation
from five_axis_slicer.simulation.job_io import load_job, save_job
from five_axis_slicer.simulation.json_stream import JsonStream
from test_simulation_parallel import _job


@pytest.mark.parametrize("chunk_size", [1, 2, 3, 7, 17, 65536])
def test_value_boundaries_unicode_escaping_and_exponents(chunk_size):
    data = {"名称": '界面"}\\[', "rows": [None, True, False, -12345, 1.234e-25,
        {"nested": ["中", "\\\"", "a" * 150]}, 9.8e120], "after": "done"}
    reader = JsonStream(StringIO(json.dumps(data, ensure_ascii=False)), chunk_size=chunk_size)
    actual = reader.object({"rows": lambda: reader.array(lambda value: value)})
    reader.finish()
    assert actual == {**data, "rows": tuple(data["rows"])}


@pytest.mark.parametrize("text", ['{"rows":[1,]}', '{"rows":[1] "x":2}',
    '{"rows":[1]}true', '{"rows":[1', '{"rows":[1e]}', '{"rows":[1.2.3]}'])
def test_malformed_or_appended_json_cannot_publish_partial_data(text):
    reader = JsonStream(StringIO(text), chunk_size=2)
    with pytest.raises(ValueError):
        reader.object({"rows": lambda: reader.array(lambda value: value)})
        reader.finish()


def test_large_array_has_bounded_reads_and_converts_each_item():
    class GuardedStream(StringIO):
        def read(self, size=-1):
            assert 0 < size <= 65536, "whole-file read is forbidden"
            return super().read(size)

    rows = [{"index": i, "label": "根部" * 30} for i in range(20000)]
    text = json.dumps({"rows": rows}, ensure_ascii=False)
    assert len(text) > 65536 * 10
    reader = JsonStream(GuardedStream(text))
    actual = reader.object({"rows": lambda: reader.array(lambda value: value["index"])})
    reader.finish()
    assert actual["rows"] == tuple(range(20000))


def test_job_field_order_and_location_chronology_roundtrip(tmp_path, monkeypatch):
    job = _job(tmp_path)
    locations = tuple(SourceLocation(i, "根部\"[}", "层一", f"point-{i}", nc_line=10+i)
                      for i in range(len(job.segments)))
    job = replace(job, source=replace(job.source, locations=locations))
    target = tmp_path / "job.json"
    save_job(target, job)
    payload = json.loads(target.read_text(encoding="utf8"))
    # Structural dispatch must use keys, not substring searches inside strings.
    payload["ignored"] = '"segments": [ and "source": {'
    target.write_text(json.dumps(dict(reversed(list(payload.items()))), ensure_ascii=False), encoding="utf8")

    def forbidden(*args, **kwargs):
        raise AssertionError("load_job must not read the whole file as text")

    monkeypatch.setattr(Path, "read_text", forbidden)
    loaded = load_job(target)
    assert loaded == job


def test_absent_deposits_still_load_and_misalignment_is_rejected(tmp_path):
    target = tmp_path / "job.json"
    save_job(target, _job(tmp_path))
    payload = json.loads(target.read_text(encoding="utf8"))
    steps = payload.pop("deposit_steps")
    target.write_text(json.dumps(payload), encoding="utf8")
    assert load_job(target).deposit_steps == ()
    payload["deposit_steps"] = steps[:-1]
    target.write_text(json.dumps(payload), encoding="utf8")
    with pytest.raises(ValueError, match="deposit steps differ"):
        load_job(target)


def test_failed_incremental_save_preserves_existing_job_and_removes_only_its_temp(tmp_path, monkeypatch):
    import five_axis_slicer.simulation.job_write as writer

    job = _job(tmp_path)
    target = tmp_path / "job.json"
    save_job(target, job)
    original = target.read_bytes()
    names = {p.name for p in tmp_path.iterdir()}
    serialize = writer._segment_json
    calls = 0

    def fail_mid_array(segment):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("injected serialization failure")
        return serialize(segment)

    monkeypatch.setattr(writer, "_segment_json", fail_mid_array)
    with pytest.raises(RuntimeError, match="injected serialization failure"):
        save_job(target, job)
    assert calls == 2
    assert target.read_bytes() == original
    assert load_job(target) == job
    assert {p.name for p in tmp_path.iterdir()} == names
