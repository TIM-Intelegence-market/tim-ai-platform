from src.research_lab.studies import s45, s46


def test_rule_is_frozen_s45_config():
    assert s46.RULE in s45.CONFIGS and s45.VERSION == "S45/1.0"


def test_verdict():
    assert s46.verdict({"n": 25, "net_mean_r": 0.1, "net_mean_r_2x_kosten": 0.01})
    assert not s46.verdict({"n": 19, "net_mean_r": 0.5, "net_mean_r_2x_kosten": 0.4})
    assert not s46.verdict({"n": 30, "net_mean_r": 0.1, "net_mean_r_2x_kosten": -0.01})
