def test_eval_checks_expected_section_and_negative_requires_no_hits():
    from commerce_hub.modules.intelligence.retrieval.company.evaluation import summarize
    rows = [
        {'expectedDocumentId':'a','expectedSection':'one','hits':[{'documentId':'a','section':'one'}]},
        {'expectedDocumentId':'a','expectedSection':'two','hits':[{'documentId':'a','section':'wrong'}]},
        {'expectedDocumentId':None,'expectedSection':None,'hits':[]},
        {'expectedDocumentId':None,'expectedSection':None,'hits':[{'documentId':'a','section':'one'}]},
    ]
    assert summarize(rows) == {'positiveCount':2,'recallAt5':.5,'negativeCount':2,'noAnswerAccuracy':.5}
