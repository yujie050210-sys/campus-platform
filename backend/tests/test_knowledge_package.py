"""Synthetic offline CLI acceptance; every check reads a fresh connection."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import zipfile

import pytest

BACKEND = Path(__file__).resolve().parents[1]
RUN = "from app import cli; import sys; original=cli.plan_paths; cli.plan_paths=lambda demo,**kw: original(demo,data_root=sys.argv[1],**kw); cli.main(sys.argv[2:])"


def test_package_cli_requires_offline_bound_workspace(tmp_path):
    root = tmp_path / "missing"
    env = {**os.environ, "PYTHONPATH": str(BACKEND), "DATABASE_URL": "sqlite:///" + (root/"personal/app.db").as_posix(), "FILE_STORAGE_ROOT": str(root/"personal/files"), "EVAL_EXPORT_DIR": str(root/"personal/eval")}
    result = subprocess.run([sys.executable, "-c", RUN, str(root), "package", "import", str(tmp_path/"none.zip")], cwd=tmp_path, env=env, capture_output=True, text=True)
    assert result.returncode == 2
    assert json.loads(result.stderr)["code"] == "OWNER_IMPORT_REQUIRED"
    assert not root.exists()
    # Admission is read-only and does not need a frontend distribution.
    for name,sql in (('legacy',"UPDATE alembic_version SET version_num='0014_m4b_community'"),
                     ('wrong-school','UPDATE user SET school_id=9999'),
                     ('demo','UPDATE user SET workspace_is_demo=1'),
                     ('ambiguous',"INSERT INTO user(username,password_hash,role,status,display_name,department,grade,created_at,school_id,workspace_id,workspace_generation,workspace_is_demo) SELECT 'other','!','student','active','','','',created_at,school_id,workspace_id,1,0 FROM user")):
        existing,_=_setup(tmp_path,name)
        with sqlite3.connect(existing/'personal/app.db') as db: db.execute(sql)
        before=(existing/'personal/app.db').read_bytes()
        assert _cli(tmp_path,existing,'package','import',tmp_path/'none.zip')[1]['code']=='OWNER_IMPORT_REQUIRED'
        assert (existing/'personal/app.db').read_bytes()==before
    existing,_=_setup(tmp_path,'busy')
    from app.cli import workspace_lock
    with workspace_lock(existing/'personal'):
        assert _cli(tmp_path,existing,'package','import',tmp_path/'none.zip')[1]['code']=='WORKSPACE_BUSY'


SETUP = r'''
from app.core.db import engine, SessionLocal
from app.core.migrations import ensure_current
from app.auth.workspace import initialize_owner
from app.knowledge.packages import actor_for
from app.db.models import School
from app.knowledge.service import ingest_document, publish_version
from sqlalchemy import select
from pathlib import Path
import json, sys
with engine.connect() as c: ensure_current(c)
with SessionLocal() as db:
    s=db.get(School,3442)
    if s is None:
        s=School(id=3442,code='CQUAS',name='合成学校',has_campus_kb=True,is_active=True)
        db.add(s); db.commit()
    b=initialize_owner(db,'personal',allow_create=True)
    owner=db.get(__import__('app.db.models',fromlist=['User']).User,b.owner_id)
    if json.loads(sys.argv[1]):
        first=json.loads(sys.argv[1])[0]
        owner.department=(first.get('departments') or [''])[0]
        owner.grade=(first.get('grades') or [''])[0]
        db.commit()
    a=actor_for(db,b)
    rows=[]
    for item in json.loads(sys.argv[1]):
        content=Path(item.pop('content_path')).read_bytes()
        uploaded=ingest_document(a,db,content=content,**item)
        rows.append(uploaded['version']['id'])
        if item['scope']=='campus': publish_version(a,db,rows[-1],[])
    print(json.dumps(rows))
engine.dispose()
'''


def _env(root):
    return {**os.environ, 'PYTHONPATH':str(BACKEND), 'DATABASE_URL':'sqlite:///'+(root/'personal/app.db').as_posix(),
        'FILE_STORAGE_ROOT':str(root/'personal/files'), 'EVAL_EXPORT_DIR':str(root/'personal/eval'),
        'AUTH_MODE':'local','DEMO_MODE':'false','MODEL_PROVIDER':'mock','REDIS_URL':'','EMBEDDING_BASE_URL':'','SCHOOL_ID':'3442'}


def _setup(tmp, name, docs=()):
    root=tmp/name
    (root/'personal/files').mkdir(parents=True)
    records=[]
    for i, doc in enumerate(docs):
        content=doc.get('content', '第二课堂学分需要达到30学分。学生应按本规定办理。'.encode())
        p=tmp/(name+str(i)+'.bin'); p.write_bytes(content)
        records.append(dict(title=doc.get('title','合成学分规定'),filename=doc.get('filename','rule.txt'),category='教务',
            scope=doc.get('scope','campus'),document_id=None,publisher='合成教务处',source_url='',published_at='2026-01-01',
            effective_at='2026-01-01',expires_at='2099-12-31',departments=doc.get('departments',[]),grades=doc.get('grades',[]),
            content_path=str(p)))
    r=subprocess.run([sys.executable,'-c',SETUP,json.dumps(records)],cwd=tmp,env=_env(root),capture_output=True,text=True,encoding='utf-8')
    assert r.returncode==0,r.stderr
    ids=json.loads(r.stdout)
    return root,ids


PROBE = r'''
import json,sys,uuid
from datetime import datetime,timezone
from fastapi.testclient import TestClient
from app.main import create_app
from app.core.db import SessionLocal,engine
from app.core.clock import clock
from app.db.models import DocumentVersion
from tests.conftest import owner_session
items=json.loads(sys.argv[1])
clock.now=lambda:datetime(2026,12,16,tzinfo=timezone.utc)
app=create_app(startup_context={'port':8000,'demo':False,'allow_create':False,'testing':True})
def ok(response):
    assert response.status_code==200,response.text
    return response.json()
with TestClient(app,base_url='http://127.0.0.1:8000',headers={'Origin':'http://127.0.0.1:8000'}) as client:
    owner_session(client)
    ok(client.patch('/api/v1/settings/profile',json={'department':'数学学院','grade':'2025'}))
    primary=items[0]
    vid,did=primary['version_id'],primary['document_id']
    preview=ok(client.get(f'/api/v1/admin/versions/{vid}/preview'))
    assert preview['version']['status']=='ready' and preview['chunks']
    assert client.get(f'/api/v1/library/{did}',params={'version':vid}).status_code==404
    cid=ok(client.post('/api/v1/conversations',json={'scope':'campus'}))['id']
    def ask():
        return ok(client.post(f'/api/v1/conversations/{cid}/messages',json={'content':'第二课堂学分如何认定','client_request_id':str(uuid.uuid4())}))['assistant']
    assert ask()['reason_code']=='NO_PUBLISHED_SOURCE'
    for item in items:
        ok(client.post(f"/api/v1/admin/versions/{item['version_id']}/publish",json={'replaces_version_ids':[],'expected_version':item['version_no']}))
    answer=ask()
    assert answer['status']=='answered' and answer['reason_code']=='OK' and '30' in answer['content']
    sources=[ok(client.get(f"/api/v1/sources/{c['citation_id']}")) for c in answer['citations']]
    source=next(s for s in sources if s['version_id']==vid)
    reader=ok(client.get(f'/api/v1/library/{did}',params={'version':vid}))
    paragraphs=[p for section in reader['sections'] for p in section['paragraphs']]
    assert any(source['quote'] in p['text'] for p in paragraphs)
    assert source['locator']['section_id'] in {p['section_id'] for p in paragraphs}
    from app.knowledge.package_format import portable_locator
    loc=dict(source['locator']); loc.pop('section_id',None)
    result={'quote':source['quote'],'locator':portable_locator(loc),'version_id':source['version_id'],'document_id':did}
    for department,grade in [('错误学院','2025'),('数学学院','1999'),('','')]:
        ok(client.patch('/api/v1/settings/profile',json={'department':department,'grade':grade}))
        assert client.get(f'/api/v1/library/{did}',params={'version':vid}).status_code==404
        blocked=ask(); assert blocked['status']!='answered'
    ok(client.patch('/api/v1/settings/profile',json={'department':'计算机学院','grade':'2026'}))
    with SessionLocal() as db:
        v=db.get(DocumentVersion,vid); first,last=v.effective_at,v.expires_at
    from datetime import timedelta
    for day,allowed in [(first,True),(last,True),(first-timedelta(days=1),False),(last+timedelta(days=1),False)]:
        clock.now=lambda day=day:datetime(day.year,day.month,day.day,4,tzinfo=timezone.utc)
        owner_session(client)
        response=client.get(f'/api/v1/library/{did}',params={'version':vid})
        assert response.status_code==(200 if allowed else 404),response.text
    clock.now=lambda:datetime(2026,12,16,tzinfo=timezone.utc)
    print(json.dumps(result,ensure_ascii=True))
engine.dispose()
'''


def _cli(tmp,root,*args,code=None):
    r=subprocess.run([sys.executable,'-c',code or RUN,str(root),*map(str,args)],cwd=tmp,env=_env(root),capture_output=True,text=True)
    try: result=json.loads(r.stdout if r.returncode==0 else r.stderr)
    except ValueError: pytest.fail(r.stdout+r.stderr)
    return r.returncode,result


def _export(tmp,root,ids,name='campus.zip'):
    out=tmp/name
    args=[x for i in ids for x in ('--version-id',str(i))]
    rc,body=_cli(tmp,root,'package','export',*args,'--out',out)
    assert rc==0,body
    return out


def _snapshot(root):
    tables=('document','document_version','document_section','document_chunk','document_cross_ref','ingestion_task','audit_log','user_session')
    with sqlite3.connect(root/'personal/app.db') as db:
        rows={t:db.execute('SELECT * FROM '+t+' ORDER BY id').fetchall() for t in tables}
    files={p.relative_to(root/'personal/files').as_posix():hashlib.sha256(p.read_bytes()).hexdigest() for p in (root/'personal/files').rglob('*') if p.is_file()}
    return rows,files


def _rewrite(source,target,change=None,member_change=None,compression=zipfile.ZIP_STORED):
    with zipfile.ZipFile(source) as z:
        m=json.loads(z.read('manifest.json')); members={i.filename:z.read(i) for i in z.infolist() if i.filename!='manifest.json'}
    if change: change(m)
    value={k:v for k,v in m.items() if k!='manifest_sha256'}
    m['manifest_sha256']=hashlib.sha256(json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False).encode()).hexdigest()
    if member_change: member_change(members)
    with zipfile.ZipFile(target,'w',compression=compression) as z:
        z.writestr('manifest.json',json.dumps(m,ensure_ascii=False).encode())
        for key,value in members.items(): z.writestr(key,value)
    return target


def test_package_export_whitelist_and_original_hashes(tmp_path):
    root,ids=_setup(tmp_path,'a',[{}])
    original=_snapshot(root)
    out=_export(tmp_path,root,ids)
    with zipfile.ZipFile(out) as z:
        m=json.loads(z.read('manifest.json')); v=m['documents'][0]['versions'][0]
        assert set(m)=={'schema_version','exported_at','tool_version','school','scope','chunking','documents','manifest_sha256'}
        assert set(z.namelist())=={'manifest.json',v['path']}
        assert hashlib.sha256(z.read(v['path'])).hexdigest()==v['sha256']
        raw=z.read('manifest.json')
        for forbidden in (b'file_path',b'uploaded_by',b'embedding',b'workspace_id',str(root).encode()): assert forbidden not in raw
        assert all(i.compress_type==0 and not i.extra and not i.comment for i in z.infolist())
    assert _cli(tmp_path,root,'package','export','--version-id',ids[0],'--out',out)[0]==2
    assert _snapshot(root)==original
    # Same bytes in personal storage must neither leak nor participate in campus selection.
    with sqlite3.connect(root/'personal/app.db') as db:
        db.execute("UPDATE document SET scope='personal',owner_id=(SELECT id FROM user)")
    assert _cli(tmp_path,root,'package','export','--version-id',ids[0],'--out',tmp_path/'private.zip')[1]['code']=='NOT_FOUND'
    with sqlite3.connect(root/'personal/app.db') as db:
        db.execute("UPDATE document SET scope='campus',owner_id=NULL")
        db.execute("UPDATE document_version SET file_name='secret-token=synthetic.txt'")
    assert _cli(tmp_path,root,'package','export','--version-id',ids[0],'--out',tmp_path/'sensitive.zip')[1]['code']=='PACKAGE_INVALID'
    with sqlite3.connect(root/'personal/app.db') as db: db.execute("UPDATE document_version SET file_name='rule.txt'")
    for field,value,expected in [('status','ready','PACKAGE_VERSION_CONFLICT'),('status','withdrawn','PACKAGE_VERSION_CONFLICT'),('parser_version','v1','PACKAGE_MAPPING_UNSUPPORTED')]:
        with sqlite3.connect(root/'personal/app.db') as db:
            db.execute("UPDATE document_version SET status='published',parser_version='v2'")
            db.execute('UPDATE document_version SET '+field+'=?',(value,))
        assert _cli(tmp_path,root,'package','export','--version-id',ids[0],'--out',tmp_path/'bad.zip')[1]['code']==expected


def test_package_roundtrip_conditions_and_citations(tmp_path):
    conditions={'departments':['计算机学院','数学学院'],'grades':['2026','2025']}
    a,ids=_setup(tmp_path,'a',[{**conditions,'content':'第二课堂学分需要达到30学分。学生应提交活动证明，依照《合成认定补充办法》第一条办理。'.encode()},
        {**conditions,'title':'合成认定补充办法','content':'第一条：材料应交由学院教务办公室审核并保存原始登记表。'.encode()}])
    with sqlite3.connect(a/'personal/app.db') as db:
        db.execute("UPDATE user SET department='计算机学院',grade='2026'")
        db.execute('UPDATE document_version SET version_no=3')
    out=_export(tmp_path,a,ids)
    b,_=_setup(tmp_path,'b',[{'scope':'personal','title':'不相关个人原件','content':'仅用于使本地对象编号不同。'.encode()}])
    before=_snapshot(b)
    assert _cli(tmp_path,b,'package','import',out,'--dry-run')[0]==0
    assert _snapshot(b)==before
    rc,result=_cli(tmp_path,b,'package','import',out)
    assert rc==0,result
    assert result['created_documents']==result['created_versions']==2
    assert result['items'][0]['version_id']!=ids[0]
    with sqlite3.connect(b/'personal/app.db') as db:
        v=db.execute('SELECT status,version_no,departments_json,grades_json,parser_version FROM document_version WHERE id=?',(result['items'][0]['version_id'],)).fetchone()
        assert v[:2]==('ready',3) and json.loads(v[2])==['计算机学院','数学学院'] and json.loads(v[3])==['2026','2025'] and v[4]=='v2'
        for content,parent,start,end,vector in db.execute('SELECT c.content,s.content,c.span_start,c.span_end,c.embedding_json FROM document_chunk c JOIN document_section s ON s.id=c.section_id'):
            assert parent[start:end]==content and len(json.loads(vector))==256
        assert db.execute('SELECT resolved_doc_id FROM document_cross_ref').fetchone()[0]==result['items'][1]['document_id']
    assert _snapshot(b)[0]['user_session']==[]
    probe=subprocess.run([sys.executable,'-c',PROBE,json.dumps(result['items'])],cwd=tmp_path,env=_env(b),capture_output=True,text=True)
    assert probe.returncode==0,probe.stderr
    source=json.loads(probe.stdout)
    with zipfile.ZipFile(out) as z:
        m=json.loads(z.read('manifest.json')); maps=m['documents'][0]['versions'][0]['citation_map']
    assert any(source['locator']==entry['locator'] and hashlib.sha256(source['quote'].encode()).hexdigest()==entry['content_sha256'] for entry in maps)
    back=_export(tmp_path,b,[x['version_id'] for x in result['items']],'back.zip')
    assert _cli(tmp_path,a,'package','import',back)[1]['skipped']==2
    c,_=_setup(tmp_path,'c')
    assert _cli(tmp_path,c,'package','import',back)[1]['created_versions']==2


def test_package_locator_rebuild_detects_drift(tmp_path):
    from docx import Document
    import io
    from tests.test_upload_content_guard import _text_pdf
    word=Document(); word.add_paragraph('合成表格资料'); table=word.add_table(rows=2,cols=2)
    table.cell(0,0).text='项目'; table.cell(0,1).text='学分'; table.cell(1,0).text='活动'; table.cell(1,1).text='30'
    buffer=io.BytesIO(); word.save(buffer)
    pdfbytes=_text_pdf('Synthetic campus rule: 30 credits.')
    a,ids=_setup(tmp_path,'a',[{}, {'title':'多节规定','filename':'rule.md','content':'# 第一节\n重复句子。\n\n# 第二节\n重复句子。'.replace('\n',chr(10)).encode()},
        {'title':'表格规定','filename':'table.docx','content':buffer.getvalue()}, {'title':'页面规定','filename':'page.pdf','content':pdfbytes}])
    out=_export(tmp_path,a,ids)
    b,_=_setup(tmp_path,'b')
    before=_snapshot(b)
    def drift(m): m['documents'][0]['versions'][0]['citation_map'][0]['span_end']+=1
    bad=_rewrite(out,tmp_path/'span.zip',drift)
    assert _cli(tmp_path,b,'package','import',bad)[1]['code']=='PACKAGE_LOCATOR_MISMATCH'
    assert _snapshot(b)==before
    rc,result=_cli(tmp_path,b,'package','import',out)
    assert rc==0,result
    with sqlite3.connect(b/'personal/app.db') as db:
        assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
        assert db.execute('SELECT count(*) FROM document_version').fetchone()[0]==4


def test_package_repeat_conflict_and_explicit_append(tmp_path):
    a,ids=_setup(tmp_path,'a',[{}]); out=_export(tmp_path,a,ids)
    b,_=_setup(tmp_path,'b')
    rc,first=_cli(tmp_path,b,'package','import',out); assert rc==0,first
    before=_snapshot(b)
    for source in (out,_rewrite(out,tmp_path/'retime.zip',lambda m:m.update(exported_at='2026-12-17T00:00:00Z'))):
        result=_cli(tmp_path,b,'package','import',source)[1]
        assert result['skipped']==1 and result['created_versions']==0
        assert _snapshot(b)==before
    c,newids=_setup(tmp_path,'c',[{'content':'第二课堂必须达到32学分。'.encode()}]); new=_export(tmp_path,c,newids,'new.zip')
    assert _cli(tmp_path,b,'package','import',new)[1]['code']=='PACKAGE_DOCUMENT_CONFLICT'
    rc,added=_cli(tmp_path,b,'package','import',new,'--append','d1='+str(first['items'][0]['document_id']))
    assert rc==0,added
    assert added['created_documents']==0 and added['items'][0]['version_no']==2
    with sqlite3.connect(b/'personal/app.db') as db: db.execute("UPDATE document_version SET status='withdrawn' WHERE id=?",(first['items'][0]['version_id'],))
    assert _cli(tmp_path,b,'package','import',out)[1]['code']=='PACKAGE_VERSION_CONFLICT'
    # Distinct logical documents may share a title when each group is unambiguous.
    same, same_ids=_setup(tmp_path,'same',[{'content':'第一制度使用30学分。'.encode()}, {'content':'第二制度使用32学分。'.encode()}])
    same_package=_export(tmp_path,same,same_ids,'same.zip')
    same_before=_snapshot(same)
    rc,reimported=_cli(tmp_path,same,'package','import',same_package)
    assert rc==0 and reimported['skipped']==2,reimported
    assert _snapshot(same)==same_before
    targets,target_ids=_setup(tmp_path,'targets',[{'content':'旧第一制度使用20学分。'.encode()}, {'content':'旧第二制度使用22学分。'.encode()}])
    assert _cli(tmp_path,targets,'package','import',same_package)[1]['code']=='PACKAGE_DOCUMENT_CONFLICT'
    with sqlite3.connect(targets/'personal/app.db') as db:
        documents=[db.execute('SELECT document_id FROM document_version WHERE id=?',(i,)).fetchone()[0] for i in target_ids]
    rc,appended=_cli(tmp_path,targets,'package','import',same_package,'--append',f'd1={documents[0]}','--append',f'd2={documents[1]}')
    assert rc==0 and appended['created_documents']==0 and appended['created_versions']==2,appended
    assert [x['document_id'] for x in appended['items']]==documents
    assert _cli(tmp_path,targets,'package','import',same_package)[1]['skipped']==2


def test_package_rejects_unsafe_members_and_budgets(tmp_path):
    a,ids=_setup(tmp_path,'a',[{}]); out=_export(tmp_path,a,ids)
    b,_=_setup(tmp_path,'b'); before=_snapshot(b)
    bads=[]
    bads.append(_rewrite(out,tmp_path/'traversal.zip',member_change=lambda members:members.update({'../escape.txt':b'bad'})))
    bads.append(_rewrite(out,tmp_path/'compressed.zip',compression=zipfile.ZIP_DEFLATED))
    bads.append(_rewrite(out,tmp_path/'missing-condition.zip',lambda m:m['documents'][0]['versions'][0].pop('grades')))
    bads.append(_rewrite(out,tmp_path/'false-length.zip',lambda m:m['documents'][0]['versions'][0].update(size_bytes=100)))
    crc=tmp_path/'crc.zip'; raw=bytearray(out.read_bytes())
    with zipfile.ZipFile(out) as z:
        i=z.infolist()[1]; offset=i.header_offset+30+len(i.filename.encode())
    raw[offset]^=1; crc.write_bytes(raw); bads.append(crc)
    trailer=tmp_path/'trailer.zip'; trailer.write_bytes(out.read_bytes()+b'extra'); bads.append(trailer)
    import struct
    for name,mutate in (
        ('symlink',lambda raw,cd:struct.pack_into('<L',raw,cd+38,(0o120777<<16))),
        ('forged-length',lambda raw,cd:struct.pack_into('<L',raw,22,12345)),
        ('extra-field',lambda raw,cd:struct.pack_into('<H',raw,28,1)),
        ('descriptor',lambda raw,cd:struct.pack_into('<H',raw,6,8)),
    ):
        raw=bytearray(out.read_bytes()); cd=struct.unpack_from('<L',raw,len(raw)-6)[0]
        mutate(raw,cd); path=tmp_path/(name+'.zip'); path.write_bytes(raw); bads.append(path)
    for bad in bads:
        rc,result=_cli(tmp_path,b,'package','import',bad)
        assert rc==2,(bad,result)
        assert result['code'] in {'PACKAGE_UNSAFE_PATH','PACKAGE_INVALID','PACKAGE_INTEGRITY_FAILED'}
        assert _snapshot(b)==before
    assert not (tmp_path/'escape.txt').exists()
    # Schema limits are cheap to prove directly without allocating enormous originals.
    from app.knowledge.package_format import read_manifest,manifest_digest,canonical,MAX_ORIGINAL
    from app.core.errors import AppError
    with zipfile.ZipFile(out) as z: manifest=json.loads(z.read('manifest.json'))
    for field,value,expected in [('size_bytes',MAX_ORIGINAL+1,'PACKAGE_LIMIT_EXCEEDED'),
                                  ('version_no',True,'PACKAGE_INVALID'),('grades',['','2026'],'PACKAGE_INVALID'),
                                  ('parser_version','v1','PACKAGE_MAPPING_UNSUPPORTED')]:
        candidate=json.loads(json.dumps(manifest)); candidate['documents'][0]['versions'][0][field]=value
        candidate['manifest_sha256']=manifest_digest(candidate)
        with pytest.raises(AppError) as error: read_manifest(canonical(candidate))
        assert error.value.code==expected
    with pytest.raises(AppError): read_manifest(b'{"schema_version":1,"schema_version":1}')
    with pytest.raises(AppError): read_manifest(b'['*25+b'0'+b']'*25)


def test_package_failure_is_atomic_and_recoverable(tmp_path):
    a,ids=_setup(tmp_path,'a',[{}, {'title':'另一份规定','content':'另一份合成制度。'.encode()}]); out=_export(tmp_path,a,ids)
    b,_=_setup(tmp_path,'b'); before=_snapshot(b)
    prefix="from app.knowledge import packages; "
    for fault in ("packages._vectors=lambda chunks: (_ for _ in ()).throw(ValueError('synthetic')); ",
                  "from sqlalchemy.orm import Session; Session.commit=lambda self: (_ for _ in ()).throw(ValueError('synthetic')); "):
        # Owner admission commits before importing, so inject commit failure only once import begins.
        if 'Session.commit' in fault:
            hook="original_import=packages.import_package; original_commit=__import__('sqlalchemy.orm',fromlist=['Session']).Session.commit; \ndef broken(*a,**kw):\n from sqlalchemy.orm import Session\n Session.commit=lambda self: (_ for _ in ()).throw(ValueError('synthetic'))\n return original_import(*a,**kw)\npackages.import_package=broken\n".replace('\n',chr(10))
        else: hook=fault
        code=prefix+hook+RUN
        rc,result=_cli(tmp_path,b,'package','import',out,code=code)
        assert rc==2,result
        assert _snapshot(b)==before
    rc,result=_cli(tmp_path,b,'package','import',out)
    assert rc==0,result
    after=_snapshot(b)
    assert _cli(tmp_path,b,'package','import',out)[1]['skipped']==2
    assert _snapshot(b)==after
    # Real process termination after rename must leave a recoverable orphan.
    c,_=_setup(tmp_path,'crash-before'); clean=_snapshot(c)
    patch="from app.knowledge import packages; import os; saved_rename=packages.Path.rename\ndef crash(self,*a,**kw):\n result=saved_rename(self,*a,**kw)\n os._exit(71)\npackages.Path.rename=crash\n".replace('\n',chr(10))
    r=subprocess.run([sys.executable,'-c',patch+RUN,str(c),'package','import',str(out)],cwd=tmp_path,env=_env(c),capture_output=True)
    assert r.returncode==71
    assert list((c/'personal/files').glob('.package-recovery-*.json'))
    assert _cli(tmp_path,c,'package','import',out,'--dry-run')[0]==0
    assert _snapshot(c)==clean
    # Termination after commit keeps every referenced original on restart.
    d,_=_setup(tmp_path,'crash-after')
    patch="from app.knowledge import packages; import os; saved_import=packages.import_package\ndef wrapped(*a,**kw):\n from sqlalchemy.orm import Session\n commit=Session.commit\n def crash(self):\n  commit(self)\n  os._exit(72)\n Session.commit=crash\n return saved_import(*a,**kw)\npackages.import_package=wrapped\n".replace('\n',chr(10))
    r=subprocess.run([sys.executable,'-c',patch+RUN,str(d),'package','import',str(out)],cwd=tmp_path,env=_env(d),capture_output=True)
    assert r.returncode==72
    rc,recovered=_cli(tmp_path,d,'package','import',out)
    assert rc==0 and recovered['skipped']==2,recovered
    with sqlite3.connect(d/'personal/app.db') as db:
        for key,digest in db.execute('SELECT file_path,file_hash FROM document_version'):
            assert hashlib.sha256((d/'personal/files'/key).read_bytes()).hexdigest()==digest
    assert not list((d/'personal/files').glob('.package-recovery-*.json'))
