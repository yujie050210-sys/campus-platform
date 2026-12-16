"""Offline, single-owner campus package transfer. No network and no dispatch."""
from __future__ import annotations

from datetime import date, datetime, timezone
import json
import hashlib
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import zipfile

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from sqlalchemy.exc import SQLAlchemyError

from app.auth.service import Actor, audit
from app.auth.workspace import verify_binding
from app.cli import _reject_links
from app.core.config import settings
from app.core.db_locks import enter_user_write_tx
from app.core.errors import AppError, not_found
from app.core.resource_limits import ingestion_slot
from app.core.storage import storage
from app.core.upload_guard import guard_general_upload
from app.db.models import Document, DocumentVersion, DocumentSection, DocumentChunk, IngestionTask, School
from app.knowledge.package_format import (CHUNKING, MAX_ORIGINAL, MAX_TOTAL, MIB, canonical, fail,
    manifest_digest, portable_locator, read_manifest, sha, validate_members, write_archive)
from app.knowledge.service import validate_build, embedding_inputs, write_build_index
from app.knowledge.sources import knowledge_access_reason
from app.rag.embedding import HashEmbeddingProvider, provider
from app.rag.parsing import parse_document


def actor_for(db, binding):
    u = verify_binding(db, binding)
    return Actor(u.id, u.role, 0, u.status, u.username, u.display_name, u.department, u.grade,
                 u.school_id, u.workspace_id, u.workspace_generation)


def _school(db, actor):
    s = db.get(School, actor.school_id, populate_existing=True)
    if s is None or not s.is_active or not s.has_campus_kb: fail('OWNER_IMPORT_REQUIRED', 'Campus library is unavailable')
    return s


def _file(key):
    raw = Path(key)
    raw = raw if raw.is_absolute() else storage.root / raw
    try:
        _reject_links(raw)
        path = storage.resolve(str(raw))
        if not path.is_file(): raise OSError()
        return path
    except (ValueError, OSError): fail('PACKAGE_INTEGRITY_FAILED', 'Local original is unavailable')


def _read_original(path, expected=None):
    limit = min(MAX_ORIGINAL, settings.upload_max_bytes)
    if limit < 1: fail('PACKAGE_LIMIT_EXCEEDED')
    with path.open('rb') as handle:
        data = handle.read(limit + 1)
    if len(data) > limit: fail('PACKAGE_LIMIT_EXCEEDED')
    if not data or (expected and sha(data) != expected): fail('PACKAGE_INTEGRITY_FAILED', 'Original digest mismatch')
    return data


def _normalize(sections, chunks, stem, title):
    for item in [*sections, *chunks]:
        if item['heading_path'] == stem:
            item['heading_path'] = title
            if item['locator'].get('heading_path') == stem: item['locator']['heading_path'] = title


def _mapping(sections, chunks):
    if [s['section_index'] for s in sections] != list(range(len(sections))): fail('PACKAGE_LOCATOR_MISMATCH')
    parents = {s['section_index']: s for s in sections}
    result = []
    for index, c in enumerate(chunks):
        p = parents.get(c['section_index'])
        a, b = c['span_start'], c['span_end']
        if (c['chunk_index'] != index or p is None or type(a) is not int or type(b) is not int
                or not 0 <= a < b <= len(p['content']) or p['content'][a:b] != c['content']
                or sha(c['content']) != c['content_hash'] or p['char_count'] != len(p['content'])
                or c['heading_path'] != p['heading_path']): fail('PACKAGE_LOCATOR_MISMATCH')
        loc = c['locator']
        if (loc.get('heading_path') != c['heading_path'] or loc.get('section_index') != c['section_index']
                or loc.get('span_start') != a or loc.get('span_end') != b): fail('PACKAGE_LOCATOR_MISMATCH')
        result.append(dict(chunk_index=index, section_index=c['section_index'], span_start=a, span_end=b,
            content_sha256=sha(c['content']), section_sha256=sha(p['content']), heading_sha256=sha(c['heading_path']),
            locator=portable_locator(loc)))
    if not result: fail('PACKAGE_MAPPING_UNSUPPORTED')
    return result


def _existing_mapping(db, v, title):
    if v.parser_version != 'v2': fail('PACKAGE_MAPPING_UNSUPPORTED')
    sections = list(db.scalars(select(DocumentSection).where(DocumentSection.version_id == v.id).order_by(DocumentSection.section_index)))
    chunks = list(db.scalars(select(DocumentChunk).where(DocumentChunk.version_id == v.id).order_by(DocumentChunk.chunk_index)))
    ids = {s.id: s.section_index for s in sections}
    try:
        ss = [dict(section_index=s.section_index, content=s.content, char_count=s.char_count, heading_path=s.heading_path, locator=json.loads(s.locator_json)) for s in sections]
        cc = [dict(chunk_index=c.chunk_index, section_index=ids[c.section_id], span_start=c.span_start, span_end=c.span_end, content=c.content,
            content_hash=c.content_hash, heading_path=c.heading_path, locator=json.loads(c.locator_json)) for c in chunks]
    except (KeyError, ValueError, TypeError): fail('PACKAGE_LOCATOR_MISMATCH')
    if len(cc) != v.chunk_count: fail('PACKAGE_LOCATOR_MISMATCH')
    _normalize(ss, cc, _file(v.file_path).stem, title)
    return _mapping(ss, cc)


def _parse(path, kind, title, budget):
    with ingestion_slot():
        parsed = parse_document(path, kind)
        budget['chars'] += parsed.char_count
        if budget['chars'] > 8_000_000: fail('PACKAGE_LIMIT_EXCEEDED')
        sections, chunks = validate_build(parsed, kind)
    budget['chunks'] += len(chunks)
    if budget['chunks'] > 10000: fail('PACKAGE_LIMIT_EXCEEDED')
    _normalize(sections, chunks, path.stem, title)
    return sections, chunks, _mapping(sections, chunks)


def _metadata(d, v):
    try:
        departments, grades = json.loads(v.departments_json), json.loads(v.grades_json)
    except (ValueError, TypeError): fail('PACKAGE_METADATA_CONFLICT')
    return dict(title=d.title, category=d.category, publisher=v.publisher,
        published_at=v.published_at.isoformat() if v.published_at else None,
        effective_at=v.effective_at.isoformat() if v.effective_at else None,
        expires_at=v.expires_at.isoformat() if v.expires_at else None,
        departments=departments, grades=grades, file_type=v.file_type)


def _portable_metadata(d, v):
    return {**{k: d[k] for k in ('title','category')}, **{k: v[k] for k in ('publisher','published_at','effective_at','expires_at','departments','grades','file_type')}}


def export_package(db, actor, version_ids, out, *, description=None, include_public_url=False):
    s = _school(db, actor)
    ids = list(dict.fromkeys(version_ids))
    if not 1 <= len(ids) <= 32: fail('PACKAGE_LIMIT_EXCEEDED')
    documents, originals, seen, budget = {}, {}, set(), dict(chars=0, chunks=0)
    for version_id in ids:
        v = db.get(DocumentVersion, version_id, populate_existing=True)
        d = db.get(Document, v.document_id, populate_existing=True) if v else None
        if not d or d.scope != 'campus' or d.owner_id is not None or d.school_id != actor.school_id: raise not_found()
        if (d.is_demo or v.is_demo or d.status != 'active' or v.status != 'published' or v.build_state != 'succeeded'
                or v.needs_ocr or knowledge_access_reason(actor, db, d, v)):
            fail('PACKAGE_VERSION_CONFLICT', 'Only currently readable published complete campus versions may be exported')
        path = _file(v.file_path)
        data = _read_original(path, v.file_hash)
        if v.file_hash in seen: fail('PACKAGE_VERSION_CONFLICT', 'Repeated original hash')
        seen.add(v.file_hash)
        if v.file_type in {'txt','md','markdown'}:
            try: data.decode('utf-8')
            except UnicodeError: fail('PACKAGE_INVALID', 'Text originals must use UTF-8')
        guard_general_upload('.' + v.file_type, data)
        existing = _existing_mapping(db, v, d.title)
        _, _, rebuilt = _parse(path, v.file_type, d.title, budget)
        if existing != rebuilt: fail('PACKAGE_LOCATOR_MISMATCH')
        item = {k: val for k, val in _metadata(d, v).items() if k not in ('title','category')}
        item.update(version_no=v.version_no, file_name=v.file_name, path='originals/' + v.file_hash + '.' + v.file_type,
            sha256=v.file_hash, size_bytes=len(data), parser_version='v2', citation_map=rebuilt)
        if include_public_url and v.source_url: item['source_url'] = v.source_url
        if d.id not in documents: documents[d.id] = dict(doc_ref='d' + str(len(documents)+1), title=d.title, category=d.category, versions=[])
        documents[d.id]['versions'].append(item); originals[item['path']] = data
        if sum(map(len, originals.values())) > MAX_TOTAL: fail('PACKAGE_LIMIT_EXCEEDED')
    manifest = dict(schema_version=1, tool_version='1.0.0', scope='campus',
        exported_at=datetime.now(timezone.utc).isoformat().replace('+00:00','Z'), school=dict(code=s.code, name=s.name),
        chunking=CHUNKING, documents=list(documents.values()))
    if description is not None: manifest['description'] = description
    target = Path(out)
    temp = target.with_name('.package-export-' + secrets.token_hex(16) + '.tmp')
    try:
        write_archive(temp, manifest, originals)
        # Atomic no-replace publication (both names are in the same directory).
        os.link(temp, target)
    except FileExistsError: fail('PACKAGE_IO_ERROR', 'Export destination already exists')
    finally:
        if temp.exists(): temp.unlink()
    return dict(created_documents=0, created_versions=0, skipped=0, exported_versions=len(ids), items=[
        dict(doc_ref=d['doc_ref'], source_version_no=v['version_no'], sha256=v['sha256'], decision='exported',
             document_id=None, version_id=None, version_no=v['version_no'], status='published') for d in documents.values() for v in d['versions']])


def _normal(title):
    return ' '.join(title.split()).casefold()


def plan_import(db, actor, manifest, *, append=None, verify_files=True):
    s = _school(db, actor)
    if manifest['school'] != dict(code=s.code, name=s.name): fail('PACKAGE_METADATA_CONFLICT', 'School does not match this workspace')
    append = append or {}
    if set(append) - {d['doc_ref'] for d in manifest['documents']}: fail('PACKAGE_DOCUMENT_CONFLICT', 'Unknown append group')
    local_docs = list(db.scalars(select(Document).where(Document.school_id == actor.school_id, Document.scope == 'campus', Document.owner_id.is_(None))))
    items, groups, titles = [], {}, {}
    for d in manifest['documents']:
        title = _normal(d['title'])
        target = None
        if d['doc_ref'] in append:
            target = next((x for x in local_docs if x.id == append[d['doc_ref']]), None)
            if not target or target.status != 'active' or _normal(target.title) != title or target.category != d['category']: fail('PACKAGE_DOCUMENT_CONFLICT', 'Append target is unavailable or mismatched')
        group_items = []
        for v in sorted(d['versions'], key=lambda x:x['version_no']):
            matches = list(db.execute(select(Document, DocumentVersion).join(DocumentVersion).where(Document.school_id == actor.school_id,
                Document.scope == 'campus', Document.owner_id.is_(None), DocumentVersion.file_hash == v['sha256'])))
            entry = dict(doc_ref=d['doc_ref'], source_version_no=v['version_no'], sha256=v['sha256'], decision='created',
                document_id=target.id if target else None, version_id=None, version_no=v['version_no'], status='ready')
            if matches:
                if len(matches) != 1: fail('PACKAGE_VERSION_CONFLICT')
                ld, lv = matches[0]
                if target and target.id != ld.id: fail('PACKAGE_METADATA_CONFLICT')
                if ld.status != 'active' or ld.is_demo or lv.is_demo or lv.status not in ('ready','published') or lv.build_state != 'succeeded' or lv.needs_ocr: fail('PACKAGE_VERSION_CONFLICT')
                if _metadata(ld, lv) != _portable_metadata(d, v): fail('PACKAGE_METADATA_CONFLICT')
                if verify_files:
                    if len(_read_original(_file(lv.file_path), v['sha256'])) != v['size_bytes']: fail('PACKAGE_INTEGRITY_FAILED')
                    if _existing_mapping(db, lv, ld.title) != v['citation_map']: fail('PACKAGE_LOCATOR_MISMATCH')
                target = ld
                entry.update(decision='skipped', document_id=ld.id, version_id=lv.id, version_no=lv.version_no, status=lv.status)
            group_items.append(entry)
        new = [x for x in group_items if x['decision'] == 'created']
        if new:
            collisions = [x for x in local_docs if _normal(x.title) == title]
            if (target or collisions) and d['doc_ref'] not in append: fail('PACKAGE_DOCUMENT_CONFLICT', 'Explicit append is required for an existing document')
            if target:
                maximum = db.scalar(select(func.max(DocumentVersion.version_no)).where(DocumentVersion.document_id == target.id)) or 0
                for offset, entry in enumerate(new, 1): entry.update(document_id=target.id, version_no=maximum + offset)
        groups[d['doc_ref']] = target.id if target else None
        titles.setdefault(title, []).append(groups[d['doc_ref']])
        items.extend(group_items)
    for targets in titles.values():
        if len(targets) > 1 and (None in targets or len(set(targets)) != len(targets)):
            fail('PACKAGE_DOCUMENT_CONFLICT', 'Ambiguous package document title')
    return dict(created_documents=sum(1 for ref, ident in groups.items() if ident is None and any(x['doc_ref']==ref and x['decision']=='created' for x in items)),
        created_versions=sum(x['decision']=='created' for x in items), skipped=sum(x['decision']=='skipped' for x in items), items=items)


def _local_embedding():
    # Check selection without constructing the outbound provider.
    if (settings.model_provider != 'mock' and settings.embedding_base_url.strip()) or type(provider) is not HashEmbeddingProvider:
        fail('PACKAGE_EMBEDDING_UNSUPPORTED')
    if provider.model != HashEmbeddingProvider.model or type(provider.dimension) is not int or not 1 <= provider.dimension <= 4096:
        fail('PACKAGE_EMBEDDING_UNSUPPORTED')
    return provider


def _vectors(chunks):
    embedding = _local_embedding()
    vectors = embedding.embed(embedding_inputs(chunks))
    if len(vectors) != len(chunks) or any(len(v) != embedding.dimension or any(type(n) not in (int,float) or not math.isfinite(n) for n in v) for v in vectors):
        fail('PACKAGE_BUILD_FAILED', 'Invalid local embedding result')
    return vectors


def _references(db, document, chunks):
    result = []
    for c in chunks:
        for ref in c['cross_refs']:
            matches = list(db.scalars(select(Document).where(Document.title == ref['target_doc_title'], Document.scope == 'campus',
                Document.owner_id.is_(None), Document.school_id == document.school_id, Document.status == 'active')))
            result.append({**ref, 'chunk_index':c['chunk_index'], 'school_id':document.school_id,
                'resolved_doc_id':matches[0].id if len(matches)==1 else None})
    return result


def _marker(root, batch):
    return root / ('.package-recovery-' + batch + '.json')


def _write_marker(marker, keys, *, replace=False):
    temporary = marker.with_suffix('.pending') if replace else marker
    try:
        with temporary.open('x', encoding='utf-8') as output:
            json.dump({'keys': keys}, output)
            output.flush(); os.fsync(output.fileno())
        if replace: os.replace(temporary, marker)
    finally:
        if replace and temporary.exists(): temporary.unlink()


def recover_package_files(db_factory, root=None):
    """Only reclaim a complete provably orphaned program-owned batch."""
    root = Path(root or storage.root)
    _reject_links(root)
    for marker in root.glob('.package-recovery-*.json'):
        try:
            _reject_links(marker)
            match = re.fullmatch(r'\.package-recovery-([0-9a-f]{32})\.json', marker.name)
            if not match or marker.stat().st_size > 16384: raise ValueError()
            batch = match[1]
            data = json.loads(marker.read_text(encoding='utf-8'))
            keys = data['keys']
            if set(data) != {'keys'} or not isinstance(keys,list) or not 1 <= len(keys) <= 32 or len(set(keys))!=len(keys): raise ValueError()
            if any(not isinstance(k,str) or not re.fullmatch('packages/' + batch + r'/[0-9a-f]{32}\.(pdf|docx|md|markdown|txt)',k) for k in keys): raise ValueError()
            stage = root / ('.package-stage-' + batch)
            final = root / 'packages' / batch
            _reject_links(stage); _reject_links(final)
            actual = set()
            if final.exists():
                for p in final.iterdir():
                    _reject_links(p)
                    if not p.is_file(): raise ValueError()
                    actual.add(p.relative_to(root).as_posix())
                if actual != set(keys): raise ValueError()
            with db_factory() as fresh:
                rows = list(fresh.execute(select(DocumentVersion.file_path, DocumentVersion.file_hash).where(DocumentVersion.file_path.in_(keys))))
                referenced = {row[0] for row in rows}
                if len(rows) != len(referenced): raise ValueError()
                for key, digest in rows:
                    if sha(_read_original(root/key, digest)) != digest: raise ValueError()
            if referenced and referenced != set(keys): raise ValueError()
            if referenced and not final.exists(): raise ValueError()
            if not referenced and final.exists(): shutil.rmtree(final)
            if stage.exists():
                for p in stage.rglob('*'):
                    _reject_links(p)
                    relative = p.relative_to(stage).as_posix()
                    if p.is_dir():
                        if relative not in {'originals', 'derived'}: raise ValueError()
                    elif not (p.is_file() and (re.fullmatch(r'originals/[0-9a-f]{32}\.(pdf|docx|md|markdown|txt)', relative)
                            or re.fullmatch(r'derived/[0-9a-f]{64}\.json', relative))): raise ValueError()
                shutil.rmtree(stage)
            marker.unlink()
            pending = marker.with_suffix('.pending')
            if pending.exists():
                _reject_links(pending); pending.unlink()
        except Exception as exc:
            if isinstance(exc, AppError) and exc.code == 'PACKAGE_RECOVERY_REQUIRED': raise
            fail('PACKAGE_RECOVERY_REQUIRED', 'Package batch requires offline recovery')


def import_package(db, actor, source, *, dry_run=False, append=None, binding=None, db_factory=None):
    root = storage.root
    batch = secrets.token_hex(16)
    stage = root / ('.package-stage-' + batch)
    marker = _marker(root, batch)
    original_dir, derived_dir = stage/'originals', stage/'derived'
    budget = dict(chars=0, chunks=0)
    plan = None
    commit_started = committed = writing = False
    if db_factory is None:
        from sqlalchemy.orm import sessionmaker
        db_factory = sessionmaker(bind=db.get_bind())
    try:
        with Path(source).open('rb') as handle, validate_members(handle, max_original=settings.upload_max_bytes) as archive:
            try: manifest = read_manifest(archive.read('manifest.json'))
            except (zipfile.BadZipFile, EOFError): fail('PACKAGE_INTEGRITY_FAILED')
            versions = [(d,v) for d in manifest['documents'] for v in d['versions']]
            if set(archive.namelist()) != {'manifest.json', *(v['path'] for _,v in versions)}: fail('PACKAGE_UNSAFE_PATH', 'Archive member set does not match manifest')
            originals = {v['sha256']: original_dir/(secrets.token_hex(16)+'.'+v['file_type']) for _,v in versions}
            keys = ['packages/'+batch+'/'+p.name for p in originals.values()]
            _write_marker(marker, keys)
            original_dir.mkdir(parents=True); derived_dir.mkdir()
            _reject_links(stage)
            total = len(canonical(manifest))
            for d,v in versions:
                path = originals[v['sha256']]
                digest, count = hashlib.sha256(), 0
                try:
                    with archive.open(v['path']) as member, path.open('xb') as output:
                        while True:
                            data = member.read(min(65536, min(MAX_ORIGINAL,settings.upload_max_bytes)-count+1))
                            if not data: break
                            count += len(data); total += len(data)
                            if count > min(MAX_ORIGINAL,settings.upload_max_bytes) or total > MAX_TOTAL: fail('PACKAGE_LIMIT_EXCEEDED')
                            digest.update(data); output.write(data)
                        output.flush(); os.fsync(output.fileno())
                except (zipfile.BadZipFile, EOFError): fail('PACKAGE_INTEGRITY_FAILED')
                if count != v['size_bytes'] or digest.hexdigest() != v['sha256']: fail('PACKAGE_INTEGRITY_FAILED')
                data = _read_original(path,v['sha256'])
                if v['file_type'] in {'txt','md','markdown'}:
                    try: data.decode('utf-8')
                    except UnicodeError: fail('PACKAGE_INVALID', 'Text originals must use UTF-8')
                guard_general_upload('.'+v['file_type'],data)
                originals[v['sha256']] = path
                del data
        plan = plan_import(db, actor, manifest, append=append)
        _local_embedding()
        db.rollback()
        # Derivations are serialized on disk so a whole package cannot accumulate vectors in RAM.
        builds = {}
        for d,v in versions:
            entry = next(x for x in plan['items'] if x['sha256']==v['sha256'])
            if entry['decision']=='skipped': continue
            try:
                sections, chunks, mapping = _parse(originals[v['sha256']],v['file_type'],d['title'],budget)
                if mapping != v['citation_map']: fail('PACKAGE_LOCATOR_MISMATCH')
                with ingestion_slot(): vectors = _vectors(chunks)
                derived = derived_dir/(v['sha256']+'.json')
                with derived.open('xb') as output: output.write(canonical(dict(sections=sections,chunks=chunks,vectors=vectors)))
                if sum(p.stat().st_size for p in stage.rglob('*') if p.is_file()) > 256*MIB: fail('PACKAGE_LIMIT_EXCEEDED')
                builds[v['sha256']] = derived
                del sections, chunks, vectors
            except AppError: raise
            except Exception as exc: raise AppError('PACKAGE_BUILD_FAILED','Package rebuild failed',422) from exc
        if dry_run or not plan['created_versions']:
            if binding is not None:
                current = actor_for(db,binding)
                if current.generation != actor.generation: fail('WORKSPACE_STALE')
            return plan
        writing=True
        enter_user_write_tx(db, actor.user_id)
        if binding is not None:
            try: current = actor_for(db,binding)
            except AppError: fail('WORKSPACE_STALE')
            if current.generation != actor.generation or current.school_id != actor.school_id: fail('WORKSPACE_STALE')
            actor = current
        current_plan = plan_import(db,actor,manifest,append=append)
        if current_plan != plan: fail('WORKSPACE_STALE','Package plan changed')
        docs = {}
        for d in manifest['documents']:
            entries = [x for x in plan['items'] if x['doc_ref']==d['doc_ref'] and x['decision']=='created']
            if not entries: continue
            ident = entries[0]['document_id']
            document = db.get(Document,ident) if ident else Document(title=d['title'],category=d['category'],school_id=actor.school_id,scope='campus',owner_id=None,is_demo=False,status='active')
            if not ident: db.add(document); db.flush()
            docs[d['doc_ref']]=document
        final_keys = []
        for d,v in versions:
            entry = next(x for x in plan['items'] if x['sha256']==v['sha256'])
            if entry['decision']=='skipped': continue
            document=docs[d['doc_ref']]
            key='packages/'+batch+'/'+originals[v['sha256']].name
            final_keys.append(key)
            meta={k:date.fromisoformat(v[k]) if v[k] else None for k in ('published_at','effective_at','expires_at')}
            version=DocumentVersion(document_id=document.id,version_no=entry['version_no'],status='ready',file_name=v['file_name'],file_path=key,
                file_hash=v['sha256'],file_type=v['file_type'],publisher=v['publisher'],source_url=v.get('source_url',''),
                departments_json=json.dumps(v['departments'],ensure_ascii=False),grades_json=json.dumps(v['grades'],ensure_ascii=False),
                build_state='succeeded',needs_ocr=False,uploaded_by=actor.user_id,is_demo=False,parser_version='v2',
                embedding_dimension=provider.dimension,embedding_model=provider.model,**meta)
            db.add(version); db.flush()
            build=json.loads(builds[v['sha256']].read_text(encoding='utf-8'))
            write_build_index(db,version.id,build['sections'],build['chunks'],build['vectors'],_references(db,document,build['chunks']))
            version.chunk_count=len(build['chunks'])
            db.add(IngestionTask(version_id=version.id,stage='done',status='succeeded',attempt=1,progress=1.0,lease_token=None,lease_expires_at=None))
            audit(db,actor.user_id,'document.package_imported','version',version.id)
            entry.update(document_id=document.id,version_id=version.id)
            del build
        db.flush()
        # Remove the fully validated duplicates: only new originals enter this batch.
        for p in original_dir.iterdir():
            if 'packages/'+batch+'/'+p.name not in final_keys: p.unlink()
        for key in final_keys:
            p=original_dir/Path(key).name
            v=next(v for _,v in versions if originals[v['sha256']].name==p.name)
            _read_original(p,v['sha256'])
        _write_marker(marker, final_keys, replace=True)
        packages=root/'packages'
        _reject_links(packages); packages.mkdir(exist_ok=True)
        final=packages/batch
        if final.exists(): fail('PACKAGE_IO_ERROR')
        original_dir.rename(final)
        commit_started=True
        db.commit(); committed=True
        return plan
    except Exception as exc:
        db.rollback()
        if commit_started:
            if db_factory is None: fail('PACKAGE_RECOVERY_REQUIRED')
            try:
                with db_factory() as fresh:
                    keys=json.loads(marker.read_text(encoding='utf-8'))['keys']
                    refs=set(fresh.scalars(select(DocumentVersion.file_path).where(DocumentVersion.file_path.in_(keys))))
                if refs == set(keys):
                    committed=True
                    return plan
                if refs: fail('PACKAGE_RECOVERY_REQUIRED')
            except AppError: raise
            except Exception: fail('PACKAGE_RECOVERY_REQUIRED')
            fail('PACKAGE_COMMIT_FAILED','Package database commit failed')
        if isinstance(exc,AppError): raise
        if isinstance(exc,OSError): raise AppError('PACKAGE_IO_ERROR','Package file operation failed',422) from exc
        if writing or isinstance(exc,SQLAlchemyError): raise AppError('PACKAGE_COMMIT_FAILED','Package database write failed',422) from exc
        raise AppError('PACKAGE_BUILD_FAILED','Package import failed',422) from exc
    finally:
        db.rollback()
        if marker.exists():
            if db_factory is not None:
                try: recover_package_files(db_factory,root)
                except AppError:
                    if not committed: raise
        elif stage.exists():
            shutil.rmtree(stage)
