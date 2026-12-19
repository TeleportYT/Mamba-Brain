"""OpenBao reads never block the event loop once warm (M8): stale entries are served at once and refreshed in a
thread, empty paths are remembered, and a cold read from async code waits in a thread."""

import asyncio
import threading
import time

import pytest

from app.config import SecretStore


class InvalidPath(Exception):  # same name as hvac's: what OpenBao answers for an empty path
    pass


class FakeKV:
    def __init__(self, data):
        self.data, self.calls, self.threads = data, [], set()

    def read_secret_version(self, path, mount_point, raise_on_deleted_version):
        self.calls.append(path)
        self.threads.add(threading.get_ident())
        name = path.split("/", 1)[1]
        if name not in self.data:
            raise InvalidPath(name)
        return {"data": {"data": dict(self.data[name])}}


class FakeClient:
    def __init__(self, kv):
        self.secrets = type("S", (), {"kv": type("K", (), {"v2": kv})()})()

    def is_authenticated(self):
        return True


@pytest.fixture
def store(tmp_path, monkeypatch):
    (tmp_path / "role_id").write_text("r")
    (tmp_path / "secret_id").write_text("s")
    kv = FakeKV({"grafana": {"password": "one"}})
    st = SecretStore(addr="http://bao", approle_dir=str(tmp_path), ttl_s=60)
    monkeypatch.setattr(st, "_login", lambda: FakeClient(kv))
    return st, kv


def test_stale_entry_is_served_at_once_and_refreshed_in_the_background(store):
    st, kv = store
    assert st.read("grafana") == {"password": "one"}
    kv.data["grafana"] = {"password": "two"}
    st._cache["grafana"] = (time.time() - 120, st._cache["grafana"][1])  # expired
    assert st.read("grafana") == {"password": "one"}  # no wait for OpenBao
    for _ in range(50):
        if st._cache["grafana"][1] == {"password": "two"}:
            break
        time.sleep(0.02)
    assert st.read("grafana") == {"password": "two"}


def test_empty_paths_are_remembered_and_not_asked_again(store):
    st, kv = store
    for _ in range(3):
        with pytest.raises(InvalidPath):
            st.read("apic/DC1")
    assert kv.calls.count("mamba/apic/DC1") == 1


def test_cold_reads_from_async_code_run_in_a_thread(store):
    st, kv = store

    async def go():
        await st.warm(["grafana", "apic/DC1", "grafana"])
        return await st.aread("grafana")

    assert asyncio.run(go()) == {"password": "one"}
    assert threading.get_ident() not in kv.threads
    assert kv.calls.count("mamba/grafana") == 1
