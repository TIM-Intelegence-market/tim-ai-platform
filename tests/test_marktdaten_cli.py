import json

from src.research_lab.marktdaten import __main__ as cli


def test_venue_picks_recorder_and_separate_folder(tmp_path, monkeypatch, capsys):
    seen = {}

    async def fake(venue, root, symbols, seconds):
        seen[venue] = (root, symbols)
        return {"ok": 1}

    for v in ("binance", "hyperliquid"):
        monkeypatch.setattr(cli, "_run", lambda venue, root, symbols, seconds: fake(venue, root, symbols, seconds))
        assert cli.main(["record", "--venue", v, "--root", str(tmp_path), "--seconds", "1"]) == 0
    assert seen["binance"] == (tmp_path / "binance", ["BTCUSDT"])
    assert seen["hyperliquid"] == (tmp_path / "hyperliquid", ["BTC"])
    assert json.loads(capsys.readouterr().out.splitlines()[-1]) == {"ok": 1}


def test_unknown_venue_refused(tmp_path):
    import pytest
    with pytest.raises(SystemExit):
        cli.main(["record", "--venue", "kraken", "--root", str(tmp_path)])
