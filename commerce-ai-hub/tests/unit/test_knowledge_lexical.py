"""BM25 and RRF behavior, with hand-ranked examples."""
import pytest


def test_bm25_ranks_chinese_and_english_terms_and_omits_zero_hits():
    from commerce_hub.modules.intelligence.retrieval.company.lexical import bm25
    docs = {'claims': '差旅报销流程：发票与出差审批单交财务。',
            'stock': 'SKU inventory 库存不足时先检查可售库存与在途数量。',
            'leave': '请假申请由直属主管审批。'}
    assert bm25('差旅报销要什么材料', docs)[0].chunk_id == 'claims'
    assert bm25('SKU inventory', docs)[0].chunk_id == 'stock'
    assert bm25('astronomy galaxy', docs) == []
    assert len(bm25('审批', docs, limit=1)) == 1


def test_fullwidth_identifiers_share_bm25_tokens_with_ascii():
    from commerce_hub.modules.intelligence.retrieval.company.lexical import bm25, tokenize
    assert tokenize('ＳＫＵ １２３') == tokenize('SKU 123')
    assert bm25('ＳＫＵ １２３',{'sku':'SKU 123 inventory'})[0].chunk_id == 'sku'


def test_bm25_statistics_derive_only_from_given_visible_documents():
    from commerce_hub.modules.intelligence.retrieval.company.lexical import bm25
    visible = {'public': '审批 审批 材料', 'other': '库存 数量'}
    first = bm25('审批', visible)[0]
    # Hidden records are absent from the reader's input, and there is no global cached IDF.
    bm25('审批', {'secret': '审批 '*1000, 'public': '审批'})
    second = bm25('审批', visible)[0]
    assert second.score == pytest.approx(first.score)
    assert second.score > 0


def test_rrf_adds_rank_not_raw_score_and_deduplicates_channels():
    from commerce_hub.modules.intelligence.retrieval.company.lexical import rrf
    from commerce_hub.modules.intelligence.retrieval.company.types import SearchHit
    keyword = [SearchHit('k', '', 200, 'BM25'), SearchHit('both', '', 100, 'BM25')]
    vector = [SearchHit('v', '', .99, 'DENSE'), SearchHit('both', '', .8, 'DENSE')]
    merged = rrf(keyword, vector)
    assert [h.chunk_id for h in merged] == ['both', 'k', 'v']
    assert merged[0].score == pytest.approx(2/62)
    assert len(rrf(keyword, vector, limit=1)) == 1
    assert rrf([], []) == []
