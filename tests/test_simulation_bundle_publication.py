"""Transient rename failures recover; persistent failures preserve current results."""
from dataclasses import replace
from pathlib import Path

import pytest

from test_simulation_video import _result
import five_axis_slicer.simulation.bundle_publication as publication
from five_axis_slicer.simulation.persistence import save_result, load_result


def _denied(code):
    error = PermissionError('injected directory publication failure')
    error.winerror = code
    return error


@pytest.mark.parametrize('code', (5, 32))
def test_transient_windows_denial_saves_and_reopens_exact_result(tmp_path, monkeypatch, code):
    result, profile, geometries = _result()
    original = Path.rename
    attempts, delays = [], []
    monkeypatch.setattr(publication, '_IS_WINDOWS', True)
    monkeypatch.setattr(publication.time, 'sleep', delays.append)

    def rename(source, target):
        attempts.append((source, target))
        if len(attempts) < 3:
            raise _denied(code)
        return original(source, target)

    monkeypatch.setattr(Path, 'rename', rename)
    save_result(tmp_path, result, profile, geometries)
    reopened, _, _ = load_result(tmp_path)
    assert reopened == result
    assert len(attempts) == 3 and delays == [.05, .1]
    assert not list(tmp_path.glob('.simulation_*'))


def test_persistent_denial_keeps_previous_current_bundle(tmp_path, monkeypatch):
    result, profile, geometries = _result()
    old_bundle = save_result(tmp_path, result, profile, geometries)
    pointer = (tmp_path / 'current.json').read_bytes()
    changed = replace(result, source=replace(result.source, source_sha256='c'*64),
                      report=replace(result.report, source_sha256='c'*64))
    attempts, delays = [], []
    monkeypatch.setattr(publication, '_IS_WINDOWS', True)
    monkeypatch.setattr(publication.time, 'sleep', delays.append)

    def rename(source, target):
        attempts.append((source, target))
        raise _denied(5)

    monkeypatch.setattr(Path, 'rename', rename)
    with pytest.raises(PermissionError):
        save_result(tmp_path, changed, profile, geometries)
    assert len(attempts) == 4 and delays == [.05, .1, .2]
    assert (tmp_path / 'current.json').read_bytes() == pointer
    assert old_bundle.exists() and load_result(tmp_path)[0] == result
    assert not list(tmp_path.glob('.simulation_*'))


@pytest.mark.parametrize('windows, code', ((False, 5), (True, 87)))
def test_other_platform_or_error_is_not_retried(tmp_path, monkeypatch, windows, code):
    attempts = []
    monkeypatch.setattr(publication, '_IS_WINDOWS', windows)
    monkeypatch.setattr(publication.time, 'sleep', lambda _: pytest.fail('unexpected retry'))
    def rename(source, target):
        attempts.append((source, target))
        raise _denied(code)
    monkeypatch.setattr(Path, 'rename', rename)
    with pytest.raises(PermissionError):
        publication.rename_bundle(tmp_path / 'source', tmp_path / 'destination')
    assert len(attempts) == 1
