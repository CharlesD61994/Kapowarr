"""Reversible CBZ staging. Sources are opened for reading only.

Portions adapted from Pullbox services/tpb/archive.py (Adam and contributors,
GPL-3.0-or-later) and Tankarr assemble.py and archive.py (Vitoronzo De Francesco
and contributors, GPL-3.0-only). See docs/tpb/PORTING_MAP.md for revisions.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import platform
import shutil
import subprocess
import zlib
import re
import stat
import uuid
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory, TemporaryFile
from threading import Timer
from zipfile import (ZIP_DEFLATED, ZIP_STORED, BadZipFile, ZipFile, ZipInfo,
                     is_zipfile)

from PIL import Image

PAGE_LIMIT = 64 * 1024**2
METADATA_LIMIT = 1024**2
INDEX_LIMIT = 16 * 1024**2
MAX_PAGES = 30000
MAX_BYTES = 16 * 1024**3
INDEX = 'Pullbox.json'
XML = 'ComicInfo.xml'
SUFFIXES = {'.jpg', '.jpeg', '.png', '.gif', '.webp'}
Record = dict
SOURCE_SUFFIXES = {'.cbz', '.zip', '.cbr', '.rar', '.cb7', '.7z', '.7zip'}
RAR4 = b'Rar!\x1a\x07\x00'
RAR5 = b'Rar!\x1a\x07\x01\x00'
SEVEN_ZIP = b'7z\xbc\xaf\x27\x1c'


def _junk(name: str) -> bool:
    """Harmless extras often left in comic archives; never pages or the
    ComicInfo metadata that is preserved in the TPB.
    """
    parts = name.casefold().split('/')
    return ('__macosx' in parts or parts[-1].startswith('._')
            or parts[-1] in ('thumbs.db', '.ds_store', 'desktop.ini',
                             'metroninfo.xml', 'comet.xml')
            or parts[-1].endswith(('.nfo', '.sfv', '.txt', '.url', '.diz')))


def stamp(path: Path) -> list[int]:
    if path.resolve(strict=True) != path or not path.is_file():
        raise ValueError('Missing or unsafe archive')
    return _identity(path.stat())


def _identity(s):
    return [s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns]


def checksum(handle):
    sha = hashlib.sha256()
    handle.seek(0)
    for block in iter(lambda: handle.read(1024**2), b''):
        sha.update(block)
    handle.seek(0)
    return sha.hexdigest()


@contextmanager
def _open_library_file(path: Path, root: Path):
    """Tankarr's descriptor traversal, also pinning the root's ancestors."""
    path.relative_to(root)
    if not path.is_absolute() or '..' in path.parts:
        raise ValueError('Invalid source path')
    before = stamp(path)
    if os.name == 'nt':
        with path.open('rb') as handle:
            if _identity(os.fstat(handle.fileno())) != before:
                raise ValueError('Source changed')
            yield handle
        if stamp(path) != before:
            raise ValueError('Source changed')
        return
    descriptor = os.open(path.anchor, os.O_RDONLY | os.O_DIRECTORY)
    try:
        for part in path.parts[1:-1]:
            child = os.open(part, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW,
                            dir_fd=descriptor)
            os.close(descriptor)
            descriptor = child
        fd = os.open(path.name, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK,
                     dir_fd=descriptor)
        with os.fdopen(fd, 'rb') as handle:
            info = os.fstat(fd)
            if not stat.S_ISREG(info.st_mode) or _identity(info) != before:
                raise ValueError('Unsafe or changed source')
            yield handle
            if stamp(path) != before or _identity(os.fstat(fd)) != before:
                raise ValueError('Source changed while reading')
    finally:
        os.close(descriptor)


def fsync_directory(directory: Path) -> None:
    if os.name == 'nt':
        return
    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


@contextmanager
def temporary(root):
    path = root / ('.kapowarr-tpb-' + uuid.uuid4().hex + '.partial')
    with path.open('xb') as out:
        try:
            yield path, out
        finally:
            out.close()
            path.unlink(missing_ok=True)


def install(path, target, sha, repair=False):
    """Atomic, idempotent no-clobber publication, including crash replay."""
    try:
        os.link(path, target, follow_symlinks=False)
    except FileExistsError:
        if repair:
            # Only the registered private archive may be repaired. Preserve the
            # damaged bytes at a unique path; never overwrite or discard them.
            before = stamp(target)
            with _open_library_file(target, target.parent) as handle:
                damaged = checksum(handle) != sha
            if damaged:
                saved = target.parent / ('.kapowarr-tpb-damaged-' + uuid.uuid4().hex + '.cbz')
                if stamp(target) != before:
                    raise ValueError('Damaged archive changed during repair')
                os.link(target, saved, follow_symlinks=False)
                if stamp(saved)[:4] != before[:4] or stamp(target)[:4] != before[:4]:
                    raise ValueError('Damaged archive changed during repair')
                fsync_directory(target.parent)
                target.unlink()
                os.link(path, target, follow_symlinks=False)
    with _open_library_file(target, target.parent) as handle:
        if checksum(handle) != sha:
            raise ValueError('Destination contains a different file')
    path.unlink()
    fsync_directory(target.parent)


def _safe_member_name(name):
    if (not isinstance(name, str) or not name or len(name) > 1024
            or any(c in name for c in ('\\', ':', '\x00'))
            or any(p in ('', '.', '..') for p in name.rstrip('/').split('/'))):
        raise ValueError('Unsafe archive member path')
    return name.rstrip('/').split('/')


def _rar4_solid_zip(handle, temp):
    """libarchive cannot read RAR4 solid data. Use Kapowarr's own RAR binary
    to stream the validated archive to stdout, never to extract paths.
    """
    import rarfile

    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        raise ValueError('Solid RAR4 requires Kapowarr’s Linux RAR reader')
    executable = Path(__file__).resolve().parents[2] / 'lib/rar_linux_64'
    if not executable.is_file():
        raise ValueError('Kapowarr RAR reader is missing')
    with TemporaryDirectory(prefix='kapowarr-tpb-rar-') as directory:
        snapshot = Path(directory) / 'source.rar'
        handle.seek(0)
        with snapshot.open('xb') as out:
            shutil.copyfileobj(handle, out, length=1024**2)
        try:
            with rarfile.RarFile(snapshot, errors='strict') as incoming:
                if not incoming.is_solid() or incoming.needs_password() or len(incoming.volumelist()) != 1:
                    raise ValueError('Encrypted or multipart RAR files are not supported')
                members, seen, total = [], set(), 0
                for index, item in enumerate(incoming.infolist(), 1):
                    name = item.filename
                    parts = _safe_member_name(name)
                    key = name.rstrip('/').casefold()
                    if (index > MAX_PAGES + 1000 or key in seen or item.is_symlink() or item.file_redir
                            or item.flags & (rarfile.RAR_FILE_SPLIT_BEFORE | rarfile.RAR_FILE_SPLIT_AFTER)
                            or not (item.is_dir() or item.is_file())):
                        raise ValueError('Unsafe, duplicate or excessive RAR members')
                    seen.add(key)
                    if item.is_dir():
                        continue
                    size = item.file_size
                    total += size
                    if not 0 < size <= PAGE_LIMIT or total > MAX_BYTES or item.CRC is None:
                        raise ValueError('RAR member size or CRC invalid')
                    if Path(name).suffix.lower() not in SUFFIXES and name != INDEX and parts[-1].casefold() != XML.lower() and not _junk(name):
                        raise ValueError('Unsupported archive sidecar: ' + parts[-1][:80])
                    members.append(item)
            temp.seek(0)
            temp.truncate()
            with ZipFile(temp, 'w', allowZip64=True) as target, subprocess.Popen(
                    [str(executable), 'p', '-inul', '-p-', str(snapshot)],
                    stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
                # One pass through solid data; abort a stalled reader. Independently check every CRC.
                timer = Timer(180, process.kill)
                timer.daemon = True
                timer.start()
                try:
                    for item in members:
                        remaining, crc = item.file_size, 0
                        with target.open(ZipInfo(item.filename), 'w', force_zip64=True) as out:
                            while remaining:
                                data = process.stdout.read(min(remaining, 1024**2))
                                if not data:
                                    raise ValueError('Incomplete RAR member')
                                remaining -= len(data)
                                crc = zlib.crc32(data, crc)
                                out.write(data)
                        if crc != item.CRC:
                            raise ValueError('RAR member CRC mismatch')
                    if process.stdout.read(1) or process.wait(timeout=5) != 0:
                        raise ValueError('RAR reader returned unexpected data')
                finally:
                    timer.cancel()
                    if process.poll() is None:
                        process.kill()
        except (rarfile.Error, subprocess.SubprocessError) as exc:
            raise ValueError('RAR4 solid archive could not be read') from exc


@contextmanager
def _source_zip(handle):
    """Read real ZIP/RAR/7z by signature; never extract into the library.

    Libarchive streams RAR/7z to a private anonymous ZIP only for the duration
    of the check/copy. Header, expanded-size, entry type and actual byte
    limits are checked before accepting any member. The original file is
    still pinned by _open_library_file for the entire operation.
    """
    handle.seek(0)
    magic = handle.read(8)
    handle.seek(0)
    if is_zipfile(handle):
        handle.seek(0)
        with ZipFile(handle) as z:
            yield z
        return
    if not magic.startswith((RAR4, RAR5, SEVEN_ZIP)):
        raise ValueError('Invalid comic archive signature (expected ZIP, RAR or 7z)')
    try:
        from libarchive import stream_reader
        from libarchive.exception import ArchiveError
    except ImportError as exc:
        raise ValueError('RAR/7z reader unavailable in this installation') from exc
    with TemporaryFile(mode='w+b') as temp:
        handle.seek(0)
        seen, expanded = set(), 0
        try:
            with stream_reader(handle, filter_name='none') as incoming, ZipFile(temp, 'w', allowZip64=True) as target:
                for index, item in enumerate(incoming, 1):
                    name = item.pathname
                    parts = _safe_member_name(name)
                    key = name.rstrip('/').casefold()
                    if index > MAX_PAGES + 1000 or key in seen or item.islnk or not (item.isdir or item.isfile):
                        raise ValueError('Unsafe, duplicate or excessive archive members')
                    seen.add(key)
                    if item.isdir:
                        continue
                    size = item.size
                    if not isinstance(size, int) or not 0 < size <= PAGE_LIMIT:
                        raise ValueError('Archive member size limit exceeded')
                    expanded += size
                    if expanded > MAX_BYTES:
                        raise ValueError('Expanded archive exceeds size limit')
                    if Path(name).suffix.lower() not in SUFFIXES and name != INDEX and parts[-1].casefold() != XML.lower() and not _junk(name):
                        raise ValueError('Unsupported archive sidecar: ' + parts[-1][:80])
                    actual = 0
                    with target.open(ZipInfo(name), 'w', force_zip64=True) as out:
                        for block in item.get_blocks(block_size=1024**2):
                            actual += len(block)
                            if actual > size:
                                raise ValueError('Archive member exceeds declared size')
                            out.write(block)
                    if actual != size:
                        raise ValueError('Incomplete archive member')
        except ArchiveError as exc:
            if magic.startswith(RAR4) and 'solid archive support unavailable' in str(exc).lower():
                _rar4_solid_zip(handle, temp)
            else:
                raise ValueError('RAR/7z file is damaged, encrypted or unsupported') from exc
        temp.seek(0)
        with ZipFile(temp) as z:
            yield z


def _image_members(z):
    seen, images, metadata = set(), [], {}
    expanded = 0
    if len(z.infolist()) > MAX_PAGES + 1000:
        raise ValueError('Too many archive members')
    for item in z.infolist():
        name = item.filename
        parts = name.rstrip('/').split('/')
        if (name != item.orig_filename or len(name) > 1024 or ':' in name or '\\' in name
                or any(p in ('', '.', '..') for p in parts) or name.casefold() in seen
                or stat.S_IFMT(item.external_attr >> 16) not in (0, stat.S_IFREG, stat.S_IFDIR)
                or item.flag_bits & 1 or item.compress_type not in (ZIP_STORED, ZIP_DEFLATED)):
            raise ValueError('Unsafe, encrypted or duplicate archive member')
        seen.add(name.casefold())
        if item.is_dir() or _junk(name):
            continue
        expanded += item.file_size
        if expanded > MAX_BYTES or not 0 < item.file_size <= PAGE_LIMIT:
            raise ValueError('Archive size limit exceeded')
        if Path(name).suffix.lower() in SUFFIXES:
            images.append(name)
        elif name == INDEX or parts[-1].casefold() == XML.lower():
            key = INDEX if name == INDEX else XML
            if key in metadata or item.file_size > (INDEX_LIMIT if key == INDEX else METADATA_LIMIT):
                raise ValueError('Ambiguous or oversized metadata')
            metadata[key] = z.read(item)
        else:
            raise ValueError('Unsupported archive sidecar: ' + parts[-1][:80])
    if not 0 < len(images) <= MAX_PAGES:
        raise ValueError('No usable pages or too many pages')
    return sorted(images, key=lambda n: [int(s) if s.isdigit() else s.casefold()
                                         for s in re.split(r'([0-9]+)', n)]), metadata


def _image(data, member):
    with Image.open(io.BytesIO(data)) as im:
        if (im.format != Image.registered_extensions().get(Path(member).suffix.lower())
                or im.width * im.height > 50_000_000):
            raise ValueError('Invalid image format or dimensions')
        im.load()


def index_bytes(memberships: list[Record], cover_pages: int) -> bytes:
    return json.dumps(
        {"version": 1, "cover_pages": cover_pages, "issues": memberships},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    ).encode()


def read_page(source: ZipFile, page: Record, position: int) -> bytes:
    member = page["member"]
    if not re.fullmatch(r"[0-9]{6}[.][a-z0-9]+", member) or int(member.split(".")[0]) != position:
        raise ValueError("Invalid issue page mapping")
    with source.open(member) as stream:
        data = stream.read(PAGE_LIMIT + 1)
    if len(data) > PAGE_LIMIT or hashlib.sha256(data).hexdigest() != page["sha256"]:
        raise ValueError("Recovered page checksum mismatch")
    return data


def issue_xml(entry: Record) -> bytes | None:
    if entry["comicinfo"] is None:
        return None
    xml = base64.b64decode(entry["comicinfo"], validate=True)
    if len(xml) > METADATA_LIMIT:
        raise ValueError("Issue metadata exceeds safety limit")
    return xml



def verify_disassembly(z, names, raw):
    """Validate the complete Pullbox v1 index, not just the requested member."""
    data = json.loads(raw)
    entries, covers = data['issues'], data['cover_pages']
    if (type(data['version']) is not int or data['version'] != 1 or type(covers) is not int or covers not in (0, 1)
            or not isinstance(entries, list) or not 1 <= len(entries) <= 500):
        raise ValueError('Unsupported Pullbox index')
    if covers:
        _image(z.read(names[0]), names[0])
    by_cv = {}
    cursor = covers + 1
    for entry in entries:
        cv = entry['ref']['comicvine_id']
        pages = entry['pages']
        if (not all(type(entry[k]) is int for k in ('first_page', 'last_page', 'original_count'))
                or type(cv) is not int or cv < 1 or cv in by_cv or entry['complete'] is not True
                or not isinstance(pages, list) or not pages
                or len(pages) != entry['original_count'] or entry['first_page'] != cursor
                or entry['last_page'] != cursor + len(pages) - 1):
            raise ValueError('Incomplete or ambiguous issue index')
        issue_xml(entry)
        for page in pages:
            if cursor > len(names) or page['member'] != names[cursor - 1]:
                raise ValueError('Page order mismatch')
            _image(read_page(z, page, cursor), page['member'])
            cursor += 1
        by_cv[cv] = entry
    if cursor != len(names) + 1:
        raise ValueError('Unmapped TPB pages')
    return by_cv


@dataclass(frozen=True)
class Source:
    path: Path
    root: Path
    version: list
    sha: str
    entries: dict
    indexed: bool


def inspect_source(path, root, cv=None, expected=None):
    """A shared archive can only supply verified, separately indexed pages."""
    version = stamp(path)
    if path.suffix.lower() not in SOURCE_SUFFIXES:
        raise ValueError(f'Unsupported source format: {path.suffix or "no extension"}')
    if version[2] > MAX_BYTES:
        raise ValueError('Source exceeds 16 GiB size limit')
    with _open_library_file(path, root) as handle:
        sha = checksum(handle)
        if expected is not None and expected != sha:
            raise ValueError('Archive checksum changed')
        with _source_zip(handle) as z:
            names, meta = _image_members(z)
            if INDEX in meta:
                if XML not in meta:
                    raise ValueError('TPB lacks ComicInfo')
                entries = verify_disassembly(z, names, meta[INDEX])
                return Source(path, root, version, sha, entries, True)
            if cv is None:
                raise ValueError('Shared archive needs a verified Pullbox.json')
            pages = []
            for name in names:
                try:
                    data = z.read(name)
                    _image(data, name)
                except (OSError, SyntaxError, BadZipFile, zlib.error):
                    raise ValueError('Damaged page ' + name.rsplit('/', 1)[-1][:60] +
                                     ', download the issue again') from None
                pages.append(dict(member=name, sha256=hashlib.sha256(data).hexdigest()))
            xml = base64.b64encode(meta[XML]).decode('ascii') if XML in meta else None
            entry = dict(source_name=path.name, source_sha256=sha, source_size=version[2],
                         original_count=len(pages), complete=True, comicinfo=xml, pages=pages)
            return Source(path, root, version, sha, {cv: entry}, False)


def _copy_pages(source, entry, target, offset):
    result = []
    if stamp(source.path) != source.version:
        raise ValueError('Source changed after verification')
    with _open_library_file(source.path, source.root) as handle, _source_zip(handle) as z:
        for i, page in enumerate(entry['pages'], offset + 1):
            data = z.read(page['member'])
            if (i > MAX_PAGES or target.fp.tell() + len(data) > MAX_BYTES
                    or hashlib.sha256(data).hexdigest() != page['sha256']):
                raise ValueError('Invalid source page or assembly limit exceeded')
            member = f'{i:06d}' + Path(page['member']).suffix.lower()
            target.writestr(ZipInfo(member), data)
            result.append(dict(member=member, sha256=page['sha256']))
    return result


def metadata(series, book, labels, count):
    fields = dict(Series=series + ' (TPBs)', Title=book['title'], Number=book.get('volume'),
                  Format='Trade Paperback', PageCount=count, GTIN=book.get('isbn'),
                  Notes=', '.join(labels), Publisher=book.get('publisher'),
                  Summary=book.get('summary'), LanguageISO=book.get('language'),
                  **book.get('creators', {}))
    if book.get('published'):
        fields.update(zip(('Year', 'Month', 'Day'), book['published'].split('-')))
    if book.get('collection_cv'):
        fields['Web'] = f"https://comicvine.gamespot.com/issue/4000-{book['collection_cv']}/"
    xml = ET.Element('ComicInfo')
    for key, value in fields.items():
        if value:
            ET.SubElement(xml, key).text = str(value)
    payload = ET.tostring(xml, encoding='utf-8', xml_declaration=True)
    ET.fromstring(payload)
    return payload


def assemble(root, series, book, sources, refs, progress, staged, cover=None, repair_sha=None):
    """Read each issue directly, including slices of a previously built TPB."""
    members, count = [], 0
    if not refs or len(sources) != len(refs) or book.get('confidence') == 'estimated':
        raise ValueError('Incomplete or estimated boundaries')
    with temporary(root) as (path, out):
        with ZipFile(out, 'w', allowZip64=True) as target:
            if cover is not None:
                _image(cover, '000001.jpg')
                target.writestr(ZipInfo('000001.jpg'), cover)
                count = 1
            for i, (source, ref) in enumerate(zip(sources, refs), 1):
                entry = source.entries[ref['comicvine_id']]
                pages = _copy_pages(source, entry, target, count)
                label = f"{ref['series_name']} #{ref['number']}"
                identity = {k: ref[k] for k in ('comicvine_id', 'issue_id', 'series_id', 'number')}
                members.append(dict(entry, ref=identity, kapowarr=ref, label=label, pages=pages,
                                    first_page=count + 1, last_page=count + len(pages)))
                count += len(pages)
                progress(i)
            index = index_bytes(members, int(cover is not None))
            if len(index) > INDEX_LIMIT:
                raise ValueError('Issue index exceeds safety limit')
            target.writestr(ZipInfo(INDEX), index)
            target.writestr(ZipInfo(XML), metadata(series, book, [m['label'] for m in members], count))
        out.flush()
        os.fsync(out.fileno())
        out.close()
        if any(stamp(s.path) != s.version for s in sources):
            raise ValueError('Source changed during assembly')
        with path.open('rb') as handle:
            sha = checksum(handle)
        with ZipFile(path) as check:
            names, meta = _image_members(check)
            if len(names) != count or meta.get(INDEX) != index:
                raise ValueError('Index verification failed')
            ET.fromstring(check.read(XML))
        staged(sha)
        install(path, root / (sha + '.cbz'), sha, repair=sha == repair_sha)
        return sha


def recover_issue(root, source, cv):
    """Rebuild pages and original ComicInfo in a new CBZ, never over an original."""
    entry = source.entries[cv]
    xml = issue_xml(entry)
    target = root / f'{source.sha}-{cv}.cbz'
    with temporary(root) as (path, out):
        with ZipFile(out, 'w', allowZip64=True) as z:
            pages = _copy_pages(source, entry, z, 0)
            if xml is not None:
                z.writestr(ZipInfo(XML), xml)
        out.flush()
        os.fsync(out.fileno())
        out.close()
        with ZipFile(path) as check:
            if len(check.namelist()) != len(pages) + int(xml is not None):
                raise ValueError('Unexpected restored content')
            for pos, page in enumerate(pages, 1):
                read_page(check, page, pos)
            if xml is not None and check.read(XML) != xml:
                raise ValueError('Restored metadata mismatch')
        with path.open('rb') as handle:
            sha = checksum(handle)
        install(path, target, sha)
        return sha

