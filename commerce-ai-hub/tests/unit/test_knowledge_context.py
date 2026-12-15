from types import SimpleNamespace


def test_index_prefix_keeps_clause_under_its_section_heading_without_changing_text():
    from commerce_hub.modules.intelligence.retrieval.company.catalog import index_text
    text='H09-2 跨时区沟通需要记录待办与责任人。'
    result=index_text(SimpleNamespace(title='员工手册'),SimpleNamespace(title='培训沟通',locator='lines:80-88'),text)
    assert '培训沟通' in result and result.endswith(text) and len(result)<=1200
