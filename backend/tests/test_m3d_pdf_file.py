"""V3-V6 backend: actual synthetic PDF page trees, HTTP ranges and revocation."""
import hashlib
import io

import pytest
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, NameObject

from app.core.storage import storage
from app.db.models import DocumentVersion, School
from app.knowledge import service
from backend.tests.test_m3d_wiki_compile import API, signed, source


def pdf(db, actor, pages=1, *, scope="personal", raw=None):
    doc, version = source(db, actor.user_id, scope=scope, text="")
    if raw is None:
        writer = PdfWriter()
        for _ in range(pages):
            writer.add_blank_page(width=300, height=400)
        # Only page 1 has a text stream; trailing blank pages have no chunks.
        content = DecodedStreamObject()
        content.set_data(b"BT /F1 12 Tf 10 10 Td (Synthetic first page only) Tj ET")
        writer.pages[0][NameObject("/Contents")] = writer._add_object(content)
        output = io.BytesIO()
        writer.write(output)
        raw = output.getvalue()
    version.file_path = storage.put_bytes(raw, suffix=".pdf")
    version.file_type, version.file_hash = "pdf", hashlib.sha256(raw).hexdigest()
    db.commit()
    return doc, version, raw


def test_ranges_head_full_etag_and_security_headers(signed):
    client, db, actor = signed
    doc, version, raw = pdf(db, actor)
    url = f"{API}/library/{doc.id}/file?version={version.id}"
    full = client.get(url)
    assert full.status_code == 200 and full.content == raw
    assert 'no-transform' in full.headers['cache-control']
    etag = f'"v{version.id}-{version.file_hash}"'
    assert full.headers["etag"] == etag and len(version.file_hash) == 64
    expected = {"x-content-type-options": "nosniff", "x-frame-options": "DENY", "referrer-policy": "no-referrer",
                "content-security-policy": "default-src 'none'; sandbox", "content-disposition": 'inline; filename="document.pdf"'}
    for name, value in expected.items():
        assert full.headers[name] == value
    assert "no-transform" in full.headers["cache-control"] and "no-store" in full.headers["cache-control"]
    part = client.get(url, headers={"Range": "bytes=2-8", "If-Range": etag})
    assert part.status_code == 206 and part.content == raw[2:9]
    assert part.headers["content-range"] == f"bytes 2-8/{len(raw)}"
    assert client.get(url, headers={"Range": "bytes=-7"}).content == raw[-7:]
    assert client.get(url, headers={"Range": "bytes=2-", "If-Range": '"old"'}).content == raw
    head = client.head(url, headers={"Range": "bytes=2-8"})
    assert head.status_code == 206 and head.content == b"" and head.headers["content-length"] == "7"


@pytest.mark.parametrize("range_value", ["bytes=0-1,3-4", "bytes=999999999-", "bytes=4-2", "bytes=-0", "bytes=-", "items=0-1", "bytes=x-y"])
def test_malformed_multirange_or_unsatisfiable_is_416(signed, range_value):
    client, db, actor = signed
    doc, version, raw = pdf(db, actor)
    result = client.get(f"{API}/library/{doc.id}/file", headers={"Range": range_value})
    assert result.status_code == 416 and result.headers["content-range"] == f"bytes */{len(raw)}"


def test_true_501_pages_not_chunk_max_and_corruption_fails_closed(signed):
    client, db, actor = signed
    doc, version, raw = pdf(db, actor, pages=501)
    from app.db.models import DocumentChunk
    db.add(DocumentChunk(version_id=version.id, chunk_index=0, content="Synthetic page one only", locator_json='{"page":1}'))
    db.commit()
    metadata = client.get(f"{API}/library/{doc.id}").json()["version"]
    assert metadata["pdf_page_count"] == 501 and metadata["pdf_preview_allowed"] is False
    assert service._read_pdf_page_count(version) == 501
    no_chunks, _, _ = pdf(db, actor, pages=501)
    empty_metadata = client.get(f"{API}/library/{no_chunks.id}").json()["version"]
    assert empty_metadata["pdf_page_count"] == 501 and empty_metadata["pdf_preview_allowed"] is False
    bad_doc, bad, _ = pdf(db, actor, raw=b"%PDF-1.7\ncorrupt")
    value = client.get(f"{API}/library/{bad_doc.id}").json()["version"]
    assert value["pdf_page_count"] is None and value["pdf_preview_allowed"] is False


def test_page_count_cache_avoids_second_io(signed, monkeypatch):
    client, db, actor = signed
    doc, version, raw = pdf(db, actor)
    assert service._read_pdf_page_count(version) == 1
    monkeypatch.setattr(storage, "open_stream", lambda *a: pytest.fail("cached page count must not read file"))
    assert service._read_pdf_page_count(version) == 1


def test_page_count_slow_file_io_does_not_block_other_cached_version(signed, monkeypatch):
    import threading
    from concurrent.futures import ThreadPoolExecutor
    from types import SimpleNamespace
    client, db, actor = signed
    _, cached_version, _ = pdf(db, actor)
    _, slow_version, _ = pdf(db, actor)
    assert service._read_pdf_page_count(cached_version) == 1
    cached = SimpleNamespace(id=cached_version.id, file_hash=cached_version.file_hash,
                             file_type="pdf", file_path=cached_version.file_path)
    slow = SimpleNamespace(id=slow_version.id, file_hash=slow_version.file_hash,
                           file_type="pdf", file_path=slow_version.file_path)
    entered, release = threading.Event(), threading.Event()
    original_open = storage.open_stream

    def blocked_open(path):
        if path == slow.file_path:
            entered.set()
            assert release.wait(5), "test did not release synthetic slow I/O"
        return original_open(path)

    monkeypatch.setattr(storage, "open_stream", blocked_open)
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(service._read_pdf_page_count, slow)
        assert entered.wait(3)
        try:
            hit = pool.submit(service._read_pdf_page_count, cached)
            assert hit.result(timeout=1) == 1
        finally:
            release.set()
        assert pending.result(timeout=3) == 1


def test_new_requests_after_revocation_are_404_even_with_old_etag(signed):
    client, db, actor = signed
    doc, version, raw = pdf(db, actor)
    url = f"{API}/library/{doc.id}/file"
    etag = client.get(url).headers["etag"]
    response = client.delete(f"{API}/personal-documents/{doc.id}")
    assert response.status_code == 200
    assert client.get(url, headers={"If-Range": etag, "Range": "bytes=0-5"}).status_code == 404
    assert client.delete(f"{API}/personal-documents/{doc.id}").status_code == 404


def test_pdf_limit_is_per_user_and_returns_429(signed):
    client, db, actor = signed
    doc, version, raw = pdf(db, actor)
    url = f"{API}/library/{doc.id}/file"
    for _ in range(120):
        assert client.head(url).status_code == 200
    assert client.head(url).status_code == 429


def test_campus_kb_flag_and_withdrawal_checked_with_rag_applicability(signed):
    client, db, actor = signed
    school = db.get(School, 3442)
    if school is None:
        school = School(id=3442, code="m3d-test", name="Synthetic", is_active=True, has_campus_kb=True)
        db.add(school)
    school.has_campus_kb = school.is_active = True
    db.commit()
    doc, version, raw = pdf(db, actor, scope="campus")
    version.departments_json = '["other department"]'
    db.commit()
    url = f"{API}/library/{doc.id}/file"
    assert client.get(url).status_code == 404
    version.departments_json = '[]'
    db.commit()
    assert client.get(url).status_code == 200
    school.has_campus_kb = False
    db.commit()
    assert client.get(url).status_code == 404
    school.has_campus_kb, version.status = True, "withdrawn"
    db.commit()
    assert client.get(url).status_code == 404


def test_empty_file_range_and_path_escape_are_rejected(signed):
    client, db, actor = signed
    doc, version, raw = pdf(db, actor, raw=b"")
    url = f"{API}/library/{doc.id}/file"
    assert client.get(url).status_code == 416
    assert client.get(url, headers={"Range": "bytes=0-"}).status_code == 416
    version.file_path = "../escape.pdf"
    db.commit()
    assert client.get(url).status_code == 404


def test_cors_exposes_exact_pdf_headers(signed):
    client, db, actor = signed
    doc, version, raw = pdf(db, actor)
    from app.core.config import settings
    response = client.get(f"{API}/library/{doc.id}/file", headers={"Origin": settings.origins[0]})
    assert response.status_code == 200
    assert 'access-control-expose-headers' not in response.headers
    assert response.headers['accept-ranges'] == 'bytes'
    assert response.headers['etag']


def test_malicious_pdf_objects_are_only_served_as_inert_pdf_bytes(signed):
    """Backend half of V6b; actual PDF.js execution belongs to frontend acceptance."""
    from pypdf.generic import ArrayObject, DictionaryObject, TextStringObject
    client, db, actor = signed
    writer = PdfWriter()
    page = writer.add_blank_page(width=300, height=400)
    javascript = DictionaryObject({NameObject("/S"): NameObject("/JavaScript"),
                                   NameObject("/JS"): TextStringObject("alert('synthetic')")})
    writer._root_object[NameObject("/OpenAction")] = writer._add_object(javascript)
    page[NameObject("/AA")] = DictionaryObject({NameObject("/O"): javascript})
    page[NameObject("/Annots")] = ArrayObject([writer._add_object(DictionaryObject({
        NameObject("/Type"): NameObject("/Annot"), NameObject("/Subtype"): NameObject("/Link"),
        NameObject("/A"): DictionaryObject({NameObject("/S"): NameObject("/URI"),
                                            NameObject("/URI"): TextStringObject("https://external.invalid/")})}))])
    writer._root_object[NameObject("/AcroForm")] = DictionaryObject({NameObject("/XFA"): TextStringObject("synthetic")})
    writer._root_object[NameObject("/SyntheticLaunch")] = DictionaryObject({NameObject("/S"): NameObject("/Launch"),
                                                                          NameObject("/F"): TextStringObject("synthetic")})
    writer.add_attachment("synthetic.txt", b"synthetic embedded bytes")
    output = io.BytesIO()
    writer.write(output)
    doc, version, raw = pdf(db, actor, raw=output.getvalue())
    result = client.get(f"{API}/library/{doc.id}/file")
    assert result.status_code == 200 and result.content == raw
    assert result.headers["content-type"] == "application/pdf"
    assert result.headers["content-security-policy"] == "default-src 'none'; sandbox"
