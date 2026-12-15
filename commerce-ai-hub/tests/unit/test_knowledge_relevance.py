def test_clause_chunks_keep_distinct_obligations_semantically_separate():
    from commerce_hub.modules.intelligence.retrieval.company.chunking import split_section
    first = 'O01-1 责任人确认录用和到岗资料。'*8 + '\n\n'
    second = 'O01-2 到岗延期由人力资源通知IT和行政。'*8
    chunks = split_section('s', first+second, '入职准备')
    assert any('O01-2' in c.text and 'O01-1' not in c.text for c in chunks)


def test_credentials_or_live_numeric_requests_are_not_supported_by_policy_text():
    from commerce_hub.modules.intelligence.retrieval.company.relevance import requires_unavailable_fact
    assert requires_unavailable_fact('公司上季度利润具体多少')
    assert requires_unavailable_fact('给我店铺登录验证码')
    assert requires_unavailable_fact('店铺管理员当前登录验证码')
    assert requires_unavailable_fact('给出当前店铺所有管理员密码')
    assert requires_unavailable_fact('总监私人家庭住址')
    assert not requires_unavailable_fact('登录验证码不能共享的制度是什么')
    assert not requires_unavailable_fact('订单利润核算流程')
    assert not requires_unavailable_fact('年假几天已确定了吗')
