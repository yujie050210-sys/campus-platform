"""Strict portable package v1. Never extracts archive-controlled paths."""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import ipaddress
import json
import math
import os
from pathlib import Path
import re
import stat
import struct
from urllib.parse import urlsplit
import zipfile

from app.core.errors import AppError

MIB = 1024 * 1024
MAX_ARCHIVE, MAX_MANIFEST, MAX_TOTAL, MAX_ORIGINAL = 129*MIB, 4*MIB, 128*MIB, 25*MIB
CHUNKING = dict(parent_target=1000, parent_max=1400, child_target=320, child_overlap=50, child_hard_limit=600)
HASH = re.compile(r'[0-9a-f]{64}')
MEMBER = re.compile(r'originals/[0-9a-f]{64}\.(pdf|docx|md|markdown|txt)')
ROOT = set('schema_version exported_at tool_version school scope chunking documents manifest_sha256'.split())
VERSION = set('version_no file_name file_type path sha256 size_bytes publisher published_at effective_at expires_at departments grades parser_version citation_map'.split())
MAP = set('chunk_index section_index span_start span_end content_sha256 section_sha256 heading_sha256 locator'.split())
LOCATORS = {
    'paragraph': {'type', 'paragraph'}, 'section': {'type', 'paragraph'},
    'page': {'type', 'page', 'block_index', 'bbox', 'page_width', 'page_height'},
    'table': {'type', 'paragraph', 'page', 'block_index', 'bbox', 'page_width', 'page_height', 'table_index', 'rows', 'cols', 'merged_cells', 'table_header_sha256'},
}


def fail(code, message='Knowledge package validation failed', **detail):
    raise AppError(code, message, 422, detail)


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode('utf-8')


def sha(value):
    return hashlib.sha256(value.encode('utf-8') if isinstance(value, str) else value).hexdigest()


def manifest_digest(value):
    try:
        return sha(canonical({k: v for k, v in value.items() if k != 'manifest_sha256'}))
    except (ValueError, TypeError, UnicodeError):
        fail('PACKAGE_INVALID', 'Manifest contains an invalid value')


def _keys(value, required, optional=()):
    if not isinstance(value, dict) or not required <= value.keys() or value.keys() - required - set(optional):
        fail('PACKAGE_INVALID', 'Unexpected or missing manifest fields')


def _int(value, minimum=0, maximum=10_000_000):
    if type(value) is not int or not minimum <= value <= maximum:
        fail('PACKAGE_INVALID', 'Invalid integer')


def safe_text(value, limit, *, empty=False):
    if not isinstance(value, str) or len(value) > limit or (not empty and not value.strip()):
        fail('PACKAGE_INVALID', 'Invalid text metadata')
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        fail('PACKAGE_INVALID', 'Control characters in metadata')
    if re.search(r'(?i)(?:[a-z]:[\/]|\\|/(?:home|users|tmp|etc|var)/|(?:api[_ -]?key|password|secret|token)\s*[:=]|bearer\s+|sk-[a-z0-9]{12,}|[\w.+-]+@[\w.-]+\.[a-z]{2,}|(?<![0-9])1[3-9][0-9]{9}(?![0-9])|(?<![0-9])[0-9]{17}[0-9Xx](?![0-9]))', value):
        fail('PACKAGE_INVALID', 'Sensitive metadata must be removed before sharing')
    return value


def safe_filename(value, file_type):
    safe_text(value, 255)
    if (any(c in value for c in ('/', chr(92), ':')) or value.endswith(('.', ' ')) or value in {'.', '..'}
            or re.match(r'(?i)^(con|prn|aux|nul|com[0-9]|lpt[0-9])(?:\.|$)', value)
            or Path(value).suffix.lower() != '.' + file_type):
        fail('PACKAGE_UNSAFE_PATH', 'Unsafe display filename')


def public_url(value):
    if not isinstance(value, str) or len(value) > 500 or any(c.isspace() for c in value):
        fail('PACKAGE_INVALID', 'Invalid public URL')
    try:
        url = urlsplit(value)
        host = url.hostname or ''
        if (url.scheme != 'https' or url.username or url.password or url.query or url.fragment
                or not host or url.port not in (None, 443) or '%' in host or chr(92) in value
                or '.' not in host or host.lower().endswith(('.localhost', '.local', '.internal', '.lan'))):
            raise ValueError()
        try:
            address = ipaddress.ip_address(host)
        except ValueError:
            if re.fullmatch(r'[0-9a-fA-FxX:.]+', host): raise ValueError()
        else:
            if not address.is_global: raise ValueError()
    except (ValueError, UnicodeError):
        fail('PACKAGE_INVALID', 'URL must be public HTTPS without credentials or parameters')
    return value


def portable_locator(locator):
    if not isinstance(locator, dict): fail('PACKAGE_LOCATOR_MISMATCH')
    kind = locator.get('type')
    if not isinstance(kind, str) or kind not in LOCATORS: fail('PACKAGE_MAPPING_UNSUPPORTED')
    derived = {'heading_path', 'section_index', 'span_start', 'span_end', 'table_header'}
    if locator.keys() - LOCATORS[kind] - derived: fail('PACKAGE_MAPPING_UNSUPPORTED', 'Unsupported locator fields')
    result = {k: v for k, v in locator.items() if k in LOCATORS[kind]}
    if 'table_header' in locator: result['table_header_sha256'] = sha(locator['table_header'])
    _locator(result)
    return result


def _locator(loc):
    if not isinstance(loc, dict) or not isinstance(loc.get('type'), str) or loc['type'] not in LOCATORS: fail('PACKAGE_INVALID', 'Invalid locator')
    kind = loc['type']
    if loc.keys() - LOCATORS[kind]: fail('PACKAGE_INVALID', 'Unexpected locator fields')
    required = {'type', 'paragraph'} if kind in {'paragraph', 'section'} else (
        {'type', 'page', 'block_index', 'bbox', 'page_width', 'page_height'} if kind == 'page' else {'type', 'table_index', 'rows', 'cols'})
    if not required <= loc.keys(): fail('PACKAGE_INVALID', 'Missing locator fields')
    if kind == 'table' and not ('paragraph' in loc or {'page', 'block_index', 'bbox', 'page_width', 'page_height'} <= loc.keys()): fail('PACKAGE_INVALID')
    for key, value in loc.items():
        if key not in {'type', 'bbox', 'merged_cells', 'table_header_sha256', 'page_width', 'page_height'}: _int(value)
    if 'merged_cells' in loc and type(loc['merged_cells']) is not bool: fail('PACKAGE_INVALID')
    if 'table_header_sha256' in loc and not HASH.fullmatch(str(loc['table_header_sha256'])): fail('PACKAGE_INVALID')
    for key in ('page_width', 'page_height'):
        if key in loc and (type(loc[key]) not in (int, float) or not math.isfinite(loc[key]) or loc[key] <= 0): fail('PACKAGE_INVALID')
    if 'bbox' in loc:
        b = loc['bbox']
        if (not isinstance(b, list) or len(b) != 4 or any(type(n) not in (int, float) or not math.isfinite(n) or n < 0 or round(n, 1) != n for n in b)
                or b[0] > b[2] or b[1] > b[3] or b[2] > loc.get('page_width', 0) or b[3] > loc.get('page_height', 0)):
            fail('PACKAGE_INVALID')


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result: fail('PACKAGE_INVALID', 'Duplicate JSON key')
        result[key] = value
    return result


def read_manifest(data):
    if len(data) > MAX_MANIFEST: fail('PACKAGE_LIMIT_EXCEEDED')
    depth = 0
    quoted = escaped = False
    for c in data:
        if quoted:
            if escaped: escaped = False
            elif c == 92: escaped = True
            elif c == 34: quoted = False
        elif c == 34: quoted = True
        elif c in (91, 123):
            depth += 1
            if depth > 24: fail('PACKAGE_LIMIT_EXCEEDED')
        elif c in (93, 125): depth -= 1
    try:
        value = json.loads(data.decode('utf-8'), object_pairs_hook=_pairs, parse_constant=lambda _: fail('PACKAGE_INVALID'))
    except (ValueError, UnicodeError, RecursionError): fail('PACKAGE_INVALID', 'Manifest must be strict UTF-8 JSON')
    _keys(value, ROOT, {'description'})
    if type(value['schema_version']) is not int or value['schema_version'] != 1 or value['tool_version'] != '1.0.0': fail('PACKAGE_SCHEMA_UNSUPPORTED')
    if value['scope'] != 'campus' or value['chunking'] != CHUNKING or any(type(v) is not int for v in value['chunking'].values()): fail('PACKAGE_SCHEMA_UNSUPPORTED')
    _keys(value['school'], {'code', 'name'})
    safe_text(value['school']['code'], 16); safe_text(value['school']['name'], 120)
    try:
        if not isinstance(value['exported_at'], str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(?:\.[0-9]{1,6})?Z', value['exported_at']): raise ValueError()
        datetime.fromisoformat(value['exported_at'].replace('Z', '+00:00'))
    except ValueError: fail('PACKAGE_INVALID', 'Invalid export timestamp')
    if 'description' in value: safe_text(value['description'], 300)
    if value['manifest_sha256'] != manifest_digest(value): fail('PACKAGE_INTEGRITY_FAILED', 'Manifest digest mismatch')
    docs = value['documents']
    if not isinstance(docs, list) or not 1 <= len(docs) <= 32: fail('PACKAGE_LIMIT_EXCEEDED')
    refs, hashes = set(), set()
    count = mapping_count = total = 0
    for doc in docs:
        _keys(doc, {'doc_ref', 'title', 'category', 'versions'})
        if not isinstance(doc['doc_ref'], str) or not re.fullmatch(r'd[1-9][0-9]*', doc['doc_ref']) or doc['doc_ref'] in refs: fail('PACKAGE_INVALID')
        refs.add(doc['doc_ref']); safe_text(doc['title'], 200); safe_text(doc['category'], 64)
        if not isinstance(doc['versions'], list) or not doc['versions']: fail('PACKAGE_INVALID')
        numbers = set()
        for v in doc['versions']:
            count += 1
            if count > 32: fail('PACKAGE_LIMIT_EXCEEDED')
            _keys(v, VERSION, {'source_url'})
            _int(v['version_no'], 1, 2147483647)
            if v['version_no'] in numbers: fail('PACKAGE_INVALID')
            numbers.add(v['version_no'])
            if not isinstance(v['file_type'], str) or v['file_type'] not in {'pdf','docx','md','markdown','txt'}: fail('PACKAGE_SCHEMA_UNSUPPORTED')
            safe_filename(v['file_name'], v['file_type']); safe_text(v['publisher'], 120)
            if not isinstance(v['sha256'], str) or not HASH.fullmatch(v['sha256']) or v['sha256'] in hashes: fail('PACKAGE_INVALID')
            hashes.add(v['sha256'])
            if v['path'] != 'originals/' + v['sha256'] + '.' + v['file_type']: fail('PACKAGE_UNSAFE_PATH')
            _int(v['size_bytes'], 1, 2147483647)
            if v['size_bytes'] > MAX_ORIGINAL: fail('PACKAGE_LIMIT_EXCEEDED')
            total += v['size_bytes']
            if total > MAX_TOTAL: fail('PACKAGE_LIMIT_EXCEEDED')
            dates = {}
            for key in ('published_at', 'effective_at', 'expires_at'):
                raw = v[key]
                if raw is None and key != 'published_at': dates[key] = None; continue
                try:
                    if not isinstance(raw, str) or not re.fullmatch(r'[0-9]{4}-[0-9]{2}-[0-9]{2}', raw): raise ValueError()
                    dates[key] = date.fromisoformat(raw)
                except ValueError: fail('PACKAGE_INVALID', 'Invalid date')
            if dates['effective_at'] and dates['expires_at'] and dates['effective_at'] > dates['expires_at']: fail('PACKAGE_INVALID', 'Reversed effective interval')
            for key in ('departments','grades'):
                a = v[key]
                if not isinstance(a, list) or len(a) > 1000: fail('PACKAGE_INVALID')
                for item in a: safe_text(item, 200)
                if len(set(a)) != len(a): fail('PACKAGE_INVALID')
            if v['parser_version'] != 'v2': fail('PACKAGE_MAPPING_UNSUPPORTED')
            if 'source_url' in v: public_url(v['source_url'])
            maps = v['citation_map']
            if not isinstance(maps, list) or not maps: fail('PACKAGE_INVALID')
            mapping_count += len(maps)
            if mapping_count > 10000: fail('PACKAGE_LIMIT_EXCEEDED')
            for index, m in enumerate(maps):
                _keys(m, MAP)
                for key in ('chunk_index','section_index','span_start','span_end'): _int(m[key])
                if m['chunk_index'] != index or m['span_end'] <= m['span_start']: fail('PACKAGE_LOCATOR_MISMATCH')
                for key in ('content_sha256','section_sha256','heading_sha256'):
                    if not isinstance(m[key], str) or not HASH.fullmatch(m[key]): fail('PACKAGE_INVALID')
                _locator(m['locator'])
    return value


def validate_members(handle, *, max_original=MAX_ORIGINAL):
    """Bound the raw central directory before allowing ZipFile to allocate it."""
    handle.seek(0, 2); size = handle.tell()
    if size > MAX_ARCHIVE: fail('PACKAGE_LIMIT_EXCEEDED')
    if size < 22: fail('PACKAGE_INVALID')
    handle.seek(size - 22); end = handle.read(22)
    sig, disk, cd_disk, n_disk, count, cd_size, cd_start, comment = struct.unpack('<4s4H2LH', end)
    if sig != b'PK\x05\x06' or disk or cd_disk or n_disk != count or comment: fail('PACKAGE_INVALID')
    if count > 33 or cd_size > 65536: fail('PACKAGE_LIMIT_EXCEEDED')
    if count < 2 or cd_start + cd_size != size - 22: fail('PACKAGE_INVALID')
    handle.seek(cd_start); central = handle.read(cd_size)
    offset = cursor = total = 0
    names = set()
    for index in range(count):
        if cursor + 46 > len(central): fail('PACKAGE_INVALID')
        h = struct.unpack_from('<4s6H3L5H2L', central, cursor)
        if h[0] != b'PK\x01\x02': fail('PACKAGE_INVALID')
        _, made, needed, flags, method, tm, dt, crc, compressed, expanded, nl, el, cl, volume, internal, external, local = h
        if flags or method or needed > 20 or el or cl or volume or internal or compressed != expanded or not expanded or local != offset: fail('PACKAGE_INVALID')
        raw = central[cursor+46:cursor+46+nl]
        try: name = raw.decode('ascii')
        except UnicodeError: fail('PACKAGE_UNSAFE_PATH')
        if (len(raw) != nl or name in names or not (name == 'manifest.json' or MEMBER.fullmatch(name))
                or external & 0x18 or stat.S_IFMT(external >> 16) not in (0, stat.S_IFREG)):
            fail('PACKAGE_UNSAFE_PATH', member_index=index)
        if expanded > (MAX_MANIFEST if name == 'manifest.json' else min(MAX_ORIGINAL, max_original)): fail('PACKAGE_LIMIT_EXCEEDED')
        total += expanded
        if total > MAX_TOTAL: fail('PACKAGE_LIMIT_EXCEEDED')
        names.add(name)
        handle.seek(local); header = handle.read(30)
        if len(header) != 30: fail('PACKAGE_INVALID')
        l = struct.unpack('<4s5H3L2H', header)
        if l != (b'PK\x03\x04', needed, flags, method, tm, dt, crc, compressed, expanded, nl, 0) or handle.read(nl) != raw: fail('PACKAGE_INVALID')
        offset = local + 30 + nl + compressed
        if offset > cd_start: fail('PACKAGE_INVALID')
        cursor += 46 + nl
    if cursor != cd_size or offset != cd_start or 'manifest.json' not in names: fail('PACKAGE_INVALID')
    handle.seek(0)
    try:
        archive = zipfile.ZipFile(handle, 'r', allowZip64=False)
        if any(i.orig_filename != i.filename or i.filename not in names for i in archive.infolist()): fail('PACKAGE_UNSAFE_PATH')
        return archive
    except (zipfile.BadZipFile, ValueError): fail('PACKAGE_INVALID')


def write_archive(path, manifest, originals):
    manifest = {**manifest, 'manifest_sha256': manifest_digest(manifest)}
    data = canonical(manifest)
    read_manifest(data)
    with Path(path).open('xb') as handle:
        with zipfile.ZipFile(handle, 'w', compression=zipfile.ZIP_STORED, allowZip64=False) as archive:
            for name, content in [('manifest.json', data), *originals.items()]:
                info = zipfile.ZipInfo(name)
                info.create_system = 3
                info.external_attr = (stat.S_IFREG | 0o600) << 16
                archive.writestr(info, content)
        handle.flush(); os.fsync(handle.fileno())
    with Path(path).open('rb') as handle:
        with validate_members(handle) as archive:
            if archive.testzip() is not None: fail('PACKAGE_INTEGRITY_FAILED')
    return manifest
