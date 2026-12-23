"""The viewer builds one page from the sample snapshots, also when a result folder is missing."""
from rca.config import ROOT
from viewer.build import build


def test_page_from_the_sample_snapshots_lists_every_scenario(tmp_path):
    samples = ROOT / "snapshots" / "samples"
    page, notes = build([samples], [tmp_path / "no_such_folder"])
    out = tmp_path / "index.html"
    out.write_text(page, encoding="utf-8")
    ids = [p.stem for p in samples.glob("*.db")]
    assert out.exists() and len(ids) == 4 and notes["no_snapshot"] == []
    for scenario_id in ids:
        assert scenario_id in out.read_text(encoding="utf-8")
    assert "no data" in page and "http://" not in page and "https://" not in page
