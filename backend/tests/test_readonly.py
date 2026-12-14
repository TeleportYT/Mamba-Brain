"""The read-only guarantee, tested three ways."""

import ast
from pathlib import Path

import httpx
import pytest

from app.connectors.readonly import ReadOnlyClient, ReadOnlyTransport, ReadOnlyViolation

CONNECTORS = Path(__file__).resolve().parents[1] / "app" / "connectors"
INGESTION = Path(__file__).resolve().parents[1] / "app" / "ingestion"
FORBIDDEN_CALLS = {"post", "put", "patch", "delete", "request", "send", "stream"}


def _calls(path: Path):
    tree = ast.parse(path.read_text())
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            yield node.func.attr, node.lineno
        if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.upper() in {
                "POST", "PUT", "PATCH", "DELETE"}:
            yield f"literal:{node.value}", node.lineno


@pytest.mark.parametrize("path", sorted(CONNECTORS.glob("*.py")), ids=lambda p: p.name)
def test_no_mutation_code_paths_in_connectors(path):
    bad = [(name, ln) for name, ln in _calls(path) if name in FORBIDDEN_CALLS or name.startswith("literal:")]
    assert not bad, f"{path.name} has mutation-capable calls: {bad}"


def test_smb_opens_read_only():
    src = (INGESTION / "smb_watcher.py").read_text()
    assert 'mode="rb"' in src
    for bad in ("mode=\"w", "mode='w", ".remove(", ".rename(", ".unlink(", ".mkdir(", "rmdir"):
        assert bad not in src


def test_client_has_no_write_methods():
    c = ReadOnlyClient("t", "https://x", transport=httpx.MockTransport(lambda r: httpx.Response(200, json={})))
    for m in ("post", "put", "patch", "delete", "request", "stream"):
        assert not hasattr(c, m)
    with pytest.raises(AttributeError):
        c.post = lambda *a, **k: None  # __slots__ prevents monkey-patching one in


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE", "OPTIONS", "HEAD"])
async def test_transport_blocks_non_get(method):
    hit = []
    inner = httpx.MockTransport(lambda r: hit.append(r) or httpx.Response(200))
    async with httpx.AsyncClient(transport=ReadOnlyTransport(inner), base_url="https://apic") as c:
        with pytest.raises(ReadOnlyViolation):
            await c.request(method, "/api/node/mo/uni/tn-PROD.json")
    assert hit == []  # never reached the wire


async def test_transport_blocks_get_with_body():
    inner = httpx.MockTransport(lambda r: httpx.Response(200))
    async with httpx.AsyncClient(transport=ReadOnlyTransport(inner), base_url="https://apic") as c:
        with pytest.raises(ReadOnlyViolation):
            await c.request("GET", "/x", content=b'{"fvTenant":{}}')


async def test_get_passes():
    inner = httpx.MockTransport(lambda r: httpx.Response(200, json={"ok": 1}))
    c = ReadOnlyClient("t", "https://x", transport=inner)
    assert await c.get_json("/y") == {"ok": 1}


def test_openbao_policy_is_read_only():
    """Read-only everywhere, except the Sites page's own login path (create/update, never delete or list)."""
    hcl = (Path(__file__).resolve().parents[2] / "openbao" / "init-policies.hcl").read_text()
    writable = []
    for line in hcl.splitlines():
        if line.strip().startswith('path "secret/'):
            if line.strip().startswith('path "secret/data/mamba/sites/*"'):
                writable.append(line)
                assert '["create", "update", "read"]' in line, line
                continue
            assert '["read"]' in line or '["deny"]' in line, line
    assert len(writable) == 1


def test_secret_store_writes_only_sites():
    from app.config import SecretStore

    with pytest.raises(PermissionError):
        SecretStore(approle_dir="/nonexistent").write("apic", {"username": "x"})
