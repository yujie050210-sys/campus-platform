"""Hierarchy containment, sentence overlap, atomic tables and reference extraction."""
from app.rag import chunking
from app.rag.parsing import ParsedDocument, Segment


def split(segments):
    return chunking.split_hierarchy(ParsedDocument(segments=segments))


def test_hierarchy_exact_spans_and_global_indexes():
    sections,chunks=split([Segment(('第一句话。第二句话！第三句话；\n'*120),'第一章',{'type':'paragraph','paragraph':3})])
    assert len(sections)>1 and len(chunks)>len(sections)
    assert [s['section_index'] for s in sections]==list(range(len(sections)))
    assert [c['chunk_index'] for c in chunks]==list(range(len(chunks)))
    for c in chunks:
        s=sections[c['section_index']]
        assert s['content'][c['span_start']:c['span_end']]==c['content']
        assert len(c['content'])<=600 and len(s['content'])<=1400
        assert c['heading_path']=='第一章' and c['locator']['paragraph']==3


def test_heading_change_and_article_boundary():
    sections,_=split([Segment('甲'*350,'标题一',{}),Segment('第二条 后续内容','标题一',{}),Segment('另一节','标题二',{})])
    assert [s['content'] for s in sections]==['甲'*350,'第二条 后续内容','另一节']


def test_short_segments_merge_with_newline():
    sections,chunks=split([Segment('第一段','同标题',{}),Segment('第二段','同标题',{})])
    assert len(sections)==1 and sections[0]['content']=='第一段\n第二段'
    assert [c['content'] for c in chunks]==['第一段','第二段']
    assert [(c['span_start'],c['span_end']) for c in chunks]==[(0,3),(4,7)]


def test_overlap_begins_at_sentence_start_and_within_budget():
    sentences=[str(i).zfill(3)+'词'*16+'。' for i in range(65)]
    sections,chunks=split([Segment(''.join(sentences),'句首',{})])
    for previous,current in zip(chunks,chunks[1:]):
        if previous['section_index']!=current['section_index']:
            continue
        overlap=previous['span_end']-current['span_start']
        assert 0<=overlap<=50 and overlap<=len(previous['content'])/2
        assert any(current['content'].startswith(s) for s in sentences)


def test_small_table_stays_atomic():
    text='| 名称 | 数量 |\n| --- | --- |\n| 学分 | 3 |'
    sections,chunks=split([Segment(text,'表题',{'type':'table','table_index':0,'rows':2,'cols':2})])
    assert len(sections)==len(chunks)==1
    assert sections[0]['content']==chunks[0]['content']==text


def test_large_table_repeats_parent_header_and_preserves_child_spans():
    header='| ID | Description |\n| --- | --- |'
    rows=[f'| {i:03d} | '+('row data '*9)+'|' for i in range(50)]
    sections,chunks=split([Segment(header+'\n'+'\n'.join(rows),'Large',{'type':'table','table_index':4,'page':2})])
    assert len(sections)>1 and all(s['content'].startswith(header) for s in sections)
    assert all(len(s['content'])<=1400 for s in sections)
    for row in rows:
        assert sum(row in s['content'] for s in sections)==1
    for c in chunks:
        s=sections[c['section_index']]
        assert s['content'][c['span_start']:c['span_end']]==c['content']
        assert len(c['content'])<=600
        if c['span_start']:
            assert c['locator']['table_header']==header
        assert c['locator']['table_index']==4 and c['locator']['page']==2


def test_reference_candidates_are_deduplicated_per_child():
    _,chunks=split([Segment('依据《学生学籍管理规定》第十二条，另见《学生学籍管理规定》第十二条及《课程指南》。','引用',{})])
    assert chunks[0]['cross_refs']==[
        {'target_doc_title':'学生学籍管理规定','target_article':'十二','relation':'cites'},
        {'target_doc_title':'课程指南','target_article':'','relation':'cites'},
    ]


def test_whitespace_and_long_sentence_preserve_exact_substrings():
    sections,chunks=split([Segment('  '+('词'*2700)+'  ','长句',{'type':'page','page':1,'bbox':[0,0,100,100]})])
    assert sum(len(s['content']) for s in sections)==2700
    for c in chunks:
        assert sections[c['section_index']]['content'][c['span_start']:c['span_end']]==c['content']
        assert len(c['content'])<=600
