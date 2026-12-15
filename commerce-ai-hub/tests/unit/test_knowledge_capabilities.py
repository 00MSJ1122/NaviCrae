from types import SimpleNamespace


def test_capabilities_distinguishes_local_company_hybrid_from_external_reference():
    from commerce_hub.bootstrap.settings import Settings
    from commerce_hub.entrypoints.api.health import capabilities
    c=SimpleNamespace(settings=Settings(_env_file=None,provider_mode='replay',knowledge_retrieval_mode='HYBRID'))
    result=capabilities(c)
    assert result['milvus']=='COMPANY_KNOWLEDGE_CONFIGURED'
    assert result['companyKnowledge']['retrievalMode']=='HYBRID'
    assert result['companyKnowledge']['embeddingDimension']==1024
