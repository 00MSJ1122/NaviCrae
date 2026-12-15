"""Real text coverage and deterministic section-boundary tests."""
import hashlib
import pytest


@pytest.mark.parametrize('text', [
    '', '短段落。', '甲乙丙丁'*1200,
    '## 标题\n' + ('流程步骤。\n\n'*700),
    '```markdown\n# 仅示例\n' + '围栏内文本。'*500 + '\n```\n尾部',
])
def test_chunk_slices_cover_original_without_cross_section(text):
    from commerce_hub.modules.intelligence.retrieval.company.chunking import split_section
    chunks = split_section('section-a', text, '第二章/工作流程')
    if not text.strip():
        assert chunks == []
        return
    assert chunks[0].start == 0 and chunks[-1].end == len(text)
    covered = set()
    for ordinal, chunk in enumerate(chunks):
        assert chunk.section_id == 'section-a' and chunk.ordinal == ordinal
        assert 0 < len(chunk.text) <= 900
        assert chunk.text == text[chunk.start:chunk.end]
        assert chunk.content_hash == hashlib.sha256(chunk.text.encode()).hexdigest()
        assert chunk.locator.startswith('第二章/工作流程')
        covered.update(range(chunk.start, chunk.end))
        if ordinal:
            previous = chunks[ordinal-1]
            assert 0 <= previous.end - chunk.start <= 120
    assert len(covered) == len(text)


def test_chunk_identity_stable_and_section_owned():
    from commerce_hub.modules.intelligence.retrieval.company.chunking import split_section
    first = split_section('s1', '报销材料提交财务审核。'*120, '报销')
    assert first == split_section('s1', '报销材料提交财务审核。'*120, '报销')
    assert {c.id for c in first}.isdisjoint(c.id for c in split_section('s2', '报销材料提交财务审核。'*120, '报销'))
    assert first[0].id != split_section('s1', '已变更。'*500, '报销')[0].id
