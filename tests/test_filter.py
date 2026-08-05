from yundian.pipeline.filter import matches_keywords


def test_any_mode_matches_any_keyword():
    assert matches_keywords("云南某水利工程招标公告", ["云南", "水利"], "any")
    assert matches_keywords("北京某道路工程招标公告", ["云南", "水利"], "any") is False


def test_all_mode_requires_all_keywords():
    assert matches_keywords("云南某水利工程招标公告", ["云南", "水利"], "all")
    assert matches_keywords("云南某道路工程招标公告", ["云南", "水利"], "all") is False


def test_empty_keywords_keeps_everything():
    assert matches_keywords("任何招标公告", [], "any")


def test_compound_keyword_spaces_mean_and():
    # "云南 税务局"：标题必须同时含“云南”和“税务局”才命中
    assert matches_keywords("国家税务总局云南省税务局信息化项目", ["云南 税务局"], "any")
    assert matches_keywords("国家税务总局北京市税务局信息化项目", ["云南 税务局"], "any") is False


def test_compound_keyword_any_group_wins():
    keywords = ["云南 税务局", "云南 培训"]
    assert matches_keywords("国家税务总局云南省税务局培训项目", keywords, "any")
    assert matches_keywords("云南某单位培训项目", keywords, "any")   # 命中第二组
    assert matches_keywords("北京某税务局培训项目", keywords, "any") is False  # 无云南


def test_compound_keyword_all_mode():
    keywords = ["云南 税务局", "云南 培训"]
    # all 模式：所有组合都命中
    assert matches_keywords("国家税务总局云南省税务局培训项目", keywords, "all")
    assert matches_keywords("国家税务总局云南省税务局信息化项目", keywords, "all") is False
