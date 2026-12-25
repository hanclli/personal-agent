"""已安装技能发现与关键词提取单元测试。"""
from core.skills.loader import discover_skills, extract_price_keyword, parse_slash_skill


def test_discover_installed_price_history_skill():
    skills = discover_skills("skills")
    names = [s.name for s in skills]
    assert "price-history" in names
    ph = next(s for s in skills if s.name == "price-history")
    assert ph.display_name == "历史价格查询助手"
    assert "searchZheKou" in ph.body


def test_extract_price_keyword_strips_filler_words():
    assert extract_price_keyword("帮我查一下 iPhone 16 Pro 256G 现在是不是历史低价？") == "iPhone 16 Pro 256G"


def test_parse_slash_skill_extracts_name_and_rest():
    assert parse_slash_skill("/price-history iPhone 16 Pro") == ("price-history", "iPhone 16 Pro")
    assert parse_slash_skill("/price-history") == ("price-history", "")
    assert parse_slash_skill("普通对话") == (None, "普通对话")
