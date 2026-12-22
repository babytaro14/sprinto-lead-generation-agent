"""The report itself: it runs offline, says so when a case could not run, and one Critical failure stops the ship."""
import json

from leadengine import config, graded


def test_offline_report(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DEMO", False)
    monkeypatch.setattr(graded, "real_numbers", lambda: {"agree": 17, "labelled": 20, "cost_usd": 0.05, "differs": []})
    rep = graded.run(offline=True, out=str(tmp_path), log=lambda m: None)
    assert not [r for r in rep.rows if r["ok"] is False]
    assert sum(r["area"] == "ICP tree" for r in rep.rows) == 324
    assert rep.verdict().startswith("INCOMPLETE")              # not run is never a pass
    text = (tmp_path / "test-report.md").read_text()
    assert "17 of 20" in text and json.loads((tmp_path / "test-report.json").read_text())["totals"]


def test_one_critical_failure_stops_it():
    rep = graded.Report(log=lambda m: None)
    rep.add("x", graded.LOW, "a", "b", False, "c")
    assert rep.verdict().startswith("SHIPS")
    rep.add("x", graded.CRITICAL, "a", "b", False, "c")
    assert rep.verdict().startswith("DOES NOT SHIP")
