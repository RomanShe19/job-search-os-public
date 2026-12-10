from __future__ import annotations
import hashlib
import json
from types import SimpleNamespace

import pytest

from resume_adaptation import extension_runtime_sync as m


def test_restore_exact_original_bytes_and_remove_new_files(tmp_path, monkeypatch):
    installed=tmp_path/"installed"
    installed.mkdir()
    original=b"dirty user bytes\r\n\x00"
    (installed/"manifest.json").write_bytes(b"temporary new")
    (installed/"new.js").write_bytes(b"new source")
    backup=tmp_path/"backup"
    original_dir=backup/"originals"
    original_dir.mkdir(parents=True)
    (original_dir/"manifest.json").write_bytes(original)
    data={"schema_version":1,"installed":str(installed),"files":[
        {"name":"manifest.json","exists":True,"sha256":hashlib.sha256(original).hexdigest()},
        {"name":"new.js","exists":False,"sha256":None}]}
    (backup/"backup-manifest.json").write_text(json.dumps(data),encoding="utf8")
    monkeypatch.setattr(m,"_backup_root",lambda:backup)
    assert m.restore()["state"]=="RESTORED_VERIFIED"
    assert (installed/"manifest.json").read_bytes()==original
    assert not (installed/"new.js").exists()
    assert not (backup/"backup-manifest.json").exists()
    assert m.restore()["state"]=="NO_PENDING_BACKUP"


@pytest.mark.parametrize("state_env", ["LOCALAPPDATA", "JOB_SEARCH_OS_STATE_DIR", "XDG_STATE_HOME"])
def test_temporary_exact_sync_always_restores_even_on_exception(tmp_path,monkeypatch,state_env):
    source=tmp_path/"source"
    installed=tmp_path/"installed"
    source.mkdir()
    installed.mkdir()
    (source/"manifest.json").write_bytes(b"new")
    (source/"new.js").write_bytes(b"added")
    (installed/"manifest.json").write_bytes(b"original")
    (installed/"user_dirty.js").write_bytes(b"must stay")
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("JOB_SEARCH_OS_STATE_DIR", raising=False)
    monkeypatch.setenv(state_env,str(tmp_path))
    monkeypatch.setattr(m,"_extension_source_root",lambda:source)
    monkeypatch.setattr(m,"_discover_m23_extension",
                        lambda profile,expected_source_root:SimpleNamespace(root=installed))
    monkeypatch.setattr(m,"_application_source_digest",
                        lambda root:hashlib.sha256((root/"manifest.json").read_bytes()).hexdigest())
    with pytest.raises(RuntimeError,match="INTENTIONAL"):
        with m.temporary_exact_extension(installed) as receipt:
            assert receipt["files_changed"] == 3
            assert (installed/"manifest.json").read_bytes()==b"new"
            assert (installed/"new.js").read_bytes()==b"added"
            assert not (installed/"user_dirty.js").exists()
            raise RuntimeError("INTENTIONAL")
    assert (installed/"manifest.json").read_bytes()==b"original"
    assert (installed/"user_dirty.js").read_bytes()==b"must stay"
    assert not (installed/"new.js").exists()
    assert m.restore()["state"]=="NO_PENDING_BACKUP"


def test_restore_rejects_changed_backup_contents(tmp_path,monkeypatch):
    installed=tmp_path/"installed"
    installed.mkdir()
    backup=tmp_path/"backup"
    d=backup/"originals"
    d.mkdir(parents=True)
    (d/"x.js").write_bytes(b"tampered")
    (backup/"backup-manifest.json").write_text(json.dumps({
        "installed":str(installed),
        "files":[{"name":"x.js","exists":True,"sha256":"0"*64}]}))
    monkeypatch.setattr(m,"_backup_root",lambda:backup)
    with pytest.raises(m.ExtensionSyncError,match="BACKUP_BYTES_MISMATCH"):
        m.restore()
