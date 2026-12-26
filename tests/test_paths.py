from sentinel_guard.paths import config_dir, default_config_path, default_data_dir


def test_container_dirs(monkeypatch, tmp_path):
    monkeypatch.setenv("SENTINEL_CONFIG_DIR", str(tmp_path / "config"))
    monkeypatch.setenv("SENTINEL_DATA_DIR", str(tmp_path / "data"))
    assert config_dir() == tmp_path / "config"
    assert default_config_path() == tmp_path / "config" / "config.toml"
    assert default_data_dir() == tmp_path / "data"
