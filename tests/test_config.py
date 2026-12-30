from config import Cfg


def test_missing_config_file_uses_defaults(capsys):
    cfg = Cfg('/nonexistent/config.ini')
    assert cfg.cfg['port'] == 5000
    assert cfg.cfg['crawl_interval'] == 6
    assert 'not found' in capsys.readouterr().out
