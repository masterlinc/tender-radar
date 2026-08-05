from pathlib import Path
import yaml
from yundian.config import load_config, DEFAULTS


def test_load_config_fills_defaults(tmp_path: Path):
    cfg_file = tmp_path / "config.yaml"
    cfg_file.write_text("keywords: ['云南', '水利']\n", encoding="utf-8")
    cfg = load_config(cfg_file)
    assert cfg["keywords"] == ["云南", "水利"]
    # 未配置的字段必须回填默认值
    assert cfg["schedule"]["time"] == DEFAULTS["schedule"]["time"]


def test_load_config_missing_file_raises(tmp_path: Path):
    import pytest
    from yundian.config import ConfigError
    with pytest.raises(ConfigError):
        load_config(tmp_path / "nope.yaml")
