"""Leak check: secrets and denylisted real names are caught, reported without echoing them, and the on-prem
contract report is withheld when it would carry one out."""

from pathlib import Path

import pytest

from app import leakcheck as lc

KEY = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8"  # built at runtime so this file itself stays clean


def test_secrets_found_and_placeholders_ignored():
    deny: list = []
    rules = [h.rule for h in lc.scan_text(f"token = '{KEY}'", deny)]
    assert rules == ["secret: GitHub token", "secret: password value"]
    assert lc.scan_text("-----BEGIN RSA " + "PRIVATE KEY-----", deny)[0].rule == "secret: private key"
    assert lc.scan_text("MAMBA_LLM_API_KEY=" + "nvapi-" + "x" * 40, deny)
    for ok in ("MAMBA_LLM_API_KEY=nvapi-REPLACE_ME", "password=password,", 'password="${BAO_PASS}"',
               "conn = Connection(server, user=u, password=password)", f"{KEY}  # leakcheck: allow"):
        assert lc.scan_text(ok, deny) == [], ok


def test_denylist_reports_entry_number_not_text(tmp_path: Path):
    f = tmp_path / "deny.txt"
    f.write_text("# real names\nprod-fabric-tlv\n\\bacme-bank\\b\n")
    deny = lc.load_denylist(str(f))
    hits = lc.scan_text("ok line\nleaf in PROD-FABRIC-TLV\nfor Acme-Bank only", deny, "x.md")
    assert [str(h) for h in hits] == ["x.md:2: denylist #1", "x.md:3: denylist #2"]
    assert all("tlv" not in str(h).lower() and "acme" not in str(h).lower() for h in hits)
    f.write_text("bad[regex\n")
    with pytest.raises(ValueError, match="line 1"):
        lc.load_denylist(str(f))
    assert lc.load_denylist(str(tmp_path / "missing.txt")) == []


def test_office_files_are_checked_through_the_parsers(tmp_path: Path):
    docx = Path(__file__).resolve().parents[1] / "sample_docs" / "Standards" / "DC-Network-Standards-v3.2.docx"
    deny = [__import__("re").compile("ARP flooding", 2)]
    hits = lc.scan_files([docx], deny, docx.parents[2])
    assert hits and hits[0].rule == "denylist #1" and hits[0].path.endswith(".docx")


def test_repo_is_clean():
    root = Path(__file__).resolve().parents[2]
    assert lc.scan_files(lc.tracked_files(root), [], root) == []


def test_contract_report_withheld_on_denylist_hit(tmp_path, monkeypatch, capsys):
    from app import contract

    rows = [contract.Row("apic", "fabric nodes", contract.OK, 12, 40, note="site prod-fabric-tlv")]

    async def fake_run():
        return rows

    deny = tmp_path / "deny.txt"
    deny.write_text("prod-fabric-tlv\n")
    monkeypatch.setenv("MAMBA_DENYLIST_FILE", str(deny))
    monkeypatch.setattr(contract, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["contract", "--json", str(tmp_path / "c.json")])
    assert contract.main() == 3
    out = capsys.readouterr()
    assert "prod-fabric-tlv" not in out.out + out.err and "WITHHELD" in out.err
    assert not (tmp_path / "c.json").exists()
    rows[0].note = "ok"
    assert contract.main() == 0 and (tmp_path / "c.json").exists()
