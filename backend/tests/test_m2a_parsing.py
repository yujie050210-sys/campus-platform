"""Real DOCX/PDF fixtures: ordering, merged cells, geometry, repeated bands and OCR."""
from pathlib import Path

import pytest
from docx import Document
from pypdf import PdfWriter
from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

from app.rag.parsing import parse_document


def pdf(path, pages):
    writer=PdfWriter()
    for lines,ruled in pages:
        page=writer.add_blank_page(width=600,height=800)
        font=DictionaryObject({NameObject('/Type'):NameObject('/Font'),NameObject('/Subtype'):NameObject('/Type1'),NameObject('/BaseFont'):NameObject('/Helvetica')})
        page[NameObject('/Resources')]=DictionaryObject({NameObject('/Font'):DictionaryObject({NameObject('/F1'):writer._add_object(font)})})
        ops=[]
        for x,y,text in lines:
            ops.append(f'BT /F1 11 Tf {x} {800-y} Td ({text}) Tj ET')
        if ruled:
            ops+= [f'{x} 420 m {x} 500 l S' for x in (60,180,300)]
            ops+= [f'60 {y} m 300 {y} l S' for y in (420,460,500)]
        stream=DecodedStreamObject(); stream.set_data('\n'.join(ops).encode('ascii'))
        page[NameObject('/Contents')]=writer._add_object(stream)
    with path.open('wb') as f:
        writer.write(f)
    return path


def merged_docx(path):
    d=Document(); d.add_paragraph('Before introduction.'); d.add_heading('Rules',level=1)
    t=d.add_table(rows=3,cols=3)
    for i,row in enumerate(t.rows):
        for j,cell in enumerate(row.cells):
            cell.text=f'R{i}C{j}'
    t.cell(0,0).merge(t.cell(0,1)).text='Horizontal'
    t.cell(1,0).merge(t.cell(2,0)).text='Vertical'
    d.add_paragraph('After table.'); d.save(path)
    return path


def test_docx_body_order_and_table_locator(tmp_path):
    p=parse_document(merged_docx(tmp_path/'order.docx'),'docx')
    assert len(p.segments)==3
    assert p.segments[0].text=='Before introduction.'
    assert p.segments[1].locator=={'type':'table','table_index':0,'paragraph':2,'rows':3,'cols':3,'merged_cells':True}
    assert p.segments[2].text=='After table.'
    assert p.segments[1].heading_path=='Rules'


def test_docx_merge_inheritance_and_no_horizontal_repetition(tmp_path):
    text=parse_document(merged_docx(tmp_path/'merge.docx'),'docx').segments[1].text
    assert text.count('Horizontal')==1 and text.count('Vertical')==2
    assert '| Horizontal |  | R0C2 |' in text
    assert '| Vertical | R2C1 | R2C2 |' in text


def test_docx_nested_table_whitespace_and_pipe_escape(tmp_path):
    d=Document(); t=d.add_table(rows=2,cols=2); t.cell(0,0).text='A | B\n C'
    t.cell(0,1).text='Header'; nested=t.cell(1,0).add_table(rows=1,cols=2)
    nested.cell(0,0).text='nested-one'; nested.cell(0,1).text='nested-two'
    d.save(tmp_path/'nested.docx')
    text=parse_document(tmp_path/'nested.docx','docx').segments[0].text
    assert 'A \\| B C' in text and 'nested-one; nested-two' in text


def test_docx_all_empty_table_is_skipped(tmp_path):
    d=Document(); d.add_table(rows=2,cols=2); d.add_paragraph('Visible text'); d.save(tmp_path/'empty.docx')
    p=parse_document(tmp_path/'empty.docx','docx')
    assert [s.text for s in p.segments]==['Visible text']


def test_pdf_ruled_table_markdown_and_prose_deduplication(tmp_path):
    path=pdf(tmp_path/'table.pdf',[([(60,220,'Outside prose'),(70,325,'Name'),(190,325,'Value'),(70,365,'Alpha'),(190,365,'42'),(60,450,'After prose')],True)])
    p=parse_document(path,'pdf'); tables=[s for s in p.segments if s.locator['type']=='table']
    assert len(tables)==1
    assert tables[0].text=='| Name | Value |\n| --- | --- |\n| Alpha | 42 |'
    prose='\n'.join(s.text for s in p.segments if s.locator['type']!='table')
    assert 'Outside prose' in prose and 'After prose' in prose
    assert all(x not in prose for x in ('Name','Value','Alpha','42'))


def test_pdf_locators_geometry_and_block_order(tmp_path):
    path=pdf(tmp_path/'coords.pdf',[([(60,220,'Above'),(70,325,'H1'),(190,325,'H2'),(70,365,'A1'),(190,365,'A2'),(60,450,'Below')],True)])
    p=parse_document(path,'pdf')
    assert [s.locator['block_index'] for s in p.segments]==list(range(len(p.segments)))
    assert [s.locator['type'] for s in p.segments]==['page','table','page']
    for s in p.segments:
        loc=s.locator; x0,y0,x1,y1=loc['bbox']
        assert loc['page']==1 and loc['page_width']==600 and loc['page_height']==800
        assert 0<=x0<x1<=600 and 0<=y0<y1<=800
        assert all(round(v,1)==v for v in loc['bbox'])


def test_pdf_four_page_repeated_bands_removed_body_preserved(tmp_path):
    path=pdf(tmp_path/'bands.pdf',[([(50,35,'Campus Header'),(50,250,f'Body page {i} preserved'),(290,775,f'{i}')],False) for i in range(1,5)])
    p=parse_document(path,'pdf'); text='\n'.join(s.text for s in p.segments)
    assert 'Campus Header' not in text
    assert all(s.text not in ('1','2','3','4') for s in p.segments)
    assert all(f'Body page {i} preserved' in text for i in range(1,5))


@pytest.mark.parametrize('count',[1,2])
def test_short_pdf_keeps_header_and_27_character_text(tmp_path,count):
    exact='ABCDEFGHIJKLMNOPQRSTUVWXYZ!'
    path=pdf(tmp_path/'short.pdf',[([(50,35,exact)],False)]*count)
    p=parse_document(path,'pdf')
    assert len(p.segments)==count and not p.needs_ocr
    assert all(s.text==exact for s in p.segments)


def test_pdf_repeated_table_header_never_filtered(tmp_path):
    path=pdf(tmp_path/'table-bands.pdf',[([(70,325,'Header1'),(190,325,'Header2'),(70,365,f'Row{i}'),(190,365,'Keep')],True) for i in range(4)])
    p=parse_document(path,'pdf')
    assert len(p.segments)==4
    assert all('Header1' in s.text and 'Keep' in s.text for s in p.segments)


def test_ocr_scanned_pages_called_once_and_marked(tmp_path):
    path=pdf(tmp_path/'scan.pdf',[([],False),([],False)])
    calls=[]
    def ocr(p,n):
        calls.append((p,n)); return f'Recognized page {n}'
    p=parse_document(path,'pdf',ocr_fn=ocr)
    assert calls==[(path,1),(path,2)]
    assert [s.text for s in p.segments]==['Recognized page 1','Recognized page 2']
    assert all(s.locator['ocr'] for s in p.segments) and not p.needs_ocr


def test_no_ocr_pure_scan_and_mixed_documents_are_honest(tmp_path):
    pure=parse_document(pdf(tmp_path/'pure.pdf',[([],False)]),'pdf')
    assert pure.needs_ocr and not pure.segments
    mixed=parse_document(pdf(tmp_path/'mixed.pdf',[([(50,250,'Visible textual page data preserved.')],False),([],False)]),'pdf')
    assert mixed.needs_ocr and len(mixed.segments)==1
    assert mixed.segments[0].text=='Visible textual page data preserved.'
