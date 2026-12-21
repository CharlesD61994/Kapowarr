"""Adopt locally owned, indexed Pullbox TPBs without moving the originals.

Pullbox archive.py (GPL-3.0-or-later) stores ordered ComicVine references,
page hashes, original ComicInfo and a cover-page offset in Pullbox.json.
Local Pullbox database IDs are NOT Kapowarr IDs.
"""
import hashlib
import json
import os
import shutil
import xml.etree.ElementTree as ET
from pathlib import Path
from zipfile import BadZipFile, ZipFile

from backend.features.tpb import archive, covers, publication
from backend.features.tpb.books import Conflict, Definition, positive, read_books, save_book
from backend.features.tpb.library import resolve, series_key
from backend.features.tpb.storage import archive_path, db_path, private_root

MAX_CANDIDATES = 250
MAX_DIRS = 6000
MAX_FILES = 100000


def _location(db, volume_id):
    row = db.execute("""SELECT v.title,v.comicvine_id,v.folder,r.folder FROM volumes v
                        JOIN root_folders r ON r.id=v.root_folder WHERE v.id=?""",
                     (positive(volume_id),)).fetchone()
    if not row:
        raise LookupError('Volume not found')
    root, folder = Path(row[3]), Path(row[2] or row[3])
    if not root.is_absolute() or root.resolve(strict=True) != root:
        raise ValueError('Unsafe library root')
    folder.relative_to(root)
    return row[0], row[1], folder, root


def _candidate_paths(folder, root):
    # Pullbox uses TPB*.cbz even with a different directory layout. Also check
    # differently named archives in the selected series folder.
    paths, dirs, files = [], 0, 0
    for directory, subdirs, names in os.walk(root, followlinks=False):
        dirs += 1
        subdirs[:] = sorted(d for d in subdirs if not d.startswith('.') and
                            not (Path(directory) / d).is_symlink())
        for name in sorted(names):
            files += 1
            path = Path(directory) / name
            if name.lower().endswith('.cbz') and not path.is_symlink() and (
                    name.casefold().startswith('tpb') or folder in path.parents):
                paths.append(path)
                if len(paths) >= MAX_CANDIDATES:
                    return paths, True
            if files >= MAX_FILES:
                return paths, True
        if dirs >= MAX_DIRS:
            return paths, True
    return paths, False


def _header(path, root, title, volume_id, series_cv, db):
    """Index metadata is only a candidate; the worker proves every page later."""
    version = archive.stamp(path)
    if version[2] > archive.MAX_BYTES:
        raise ValueError('Archive exceeds size limit')
    with archive._open_library_file(path, root) as handle, ZipFile(handle) as z:
        if archive.INDEX not in z.namelist():
            if path.name.casefold().startswith('tpb'):
                raise ValueError('No Pullbox.json index; cannot safely disassemble')
            return None
        _, metadata = archive._image_members(z)
    xml = ET.fromstring(metadata[archive.XML])
    if series_key(xml.findtext('Series') or '') != series_key(title + ' (TPBs)'):
        return None
    if 'Missing collection content:' in (xml.findtext('Notes') or ''):
        raise ValueError('Pullbox marks this collection incomplete; review boundaries first')
    index = json.loads(metadata[archive.INDEX])
    if index.get('version') != 1 or not isinstance(index.get('issues'), list):
        raise ValueError('Unsupported Pullbox index')
    ids = tuple(positive(e['ref']['comicvine_id']) for e in index['issues'])
    number = xml.findtext('Number') or ''
    volume = int(number) if number.isascii() and number.isdecimal() else None
    definition = Definition(series_cv, xml.findtext('Title'), ids, volume, xml.findtext('GTIN') or '')
    items = resolve(db, ids)
    if not any(i.get('volume_id') == volume_id for i in items.values()):
        raise ValueError('No ComicVine issue belongs to the selected series run')
    for entry in index['issues']:
        ref = entry['ref']
        item = items[ref['comicvine_id']]
        if item.get('issue_id') and str(ref.get('number') or '') != str(item['number']):
            raise ValueError('Pullbox issue number differs from native metadata')
    return definition, version


def enqueue_import(db, volume_id):
    """Find candidates, queue full verification with the existing TPB worker."""
    from backend.features.tpb.worker import _start
    title, series_cv, folder, root = _location(db, volume_id)
    paths, limited = _candidate_paths(folder, root)
    queued, skipped = [], []
    for path in paths:
        try:
            header = _header(path, root, title, volume_id, series_cv, db)
            if not header:
                continue
            definition, version = header
            db.execute('SAVEPOINT pullbox_candidate')
            try:
                db.execute('UPDATE tpb_books SET revision=revision WHERE 0')
                books = read_books(db, series_cv)
                exact = [b for b in books if tuple(b['issues']) == definition.issues]
                if len(exact) > 1:
                    raise Conflict('Multiple existing TPBs have these boundaries')
                if exact:
                    book = exact[0]
                    key, rev = book['id'], book['revision']
                    if definition.isbn and book['isbn'] and definition.isbn != book['isbn']:
                        raise Conflict('ISBN conflicts with the existing TPB')
                    if db.execute('SELECT 1 FROM tpb_builds WHERE book_id=? AND revision=?',
                                  (key, rev)).fetchone():
                        # Preserve disassembled state too.
                        continue
                    if db.execute("SELECT 1 FROM tpb_jobs WHERE book_id=? AND status IN ('queued','running')",
                                  (key,)).fetchone():
                        continue
                    detail = db.execute('SELECT metadata FROM tpb_details WHERE book_id=?', (key,)).fetchone()
                    if detail and json.loads(detail[0]).get('missing_extras'):
                        raise Conflict('Confirm the existing TPB extra issues first')
                else:
                    if any((definition.volume is not None and b['volume'] == definition.volume)
                           or (definition.isbn and b['isbn'] == definition.isbn)
                           or series_key(b['title']) == series_key(definition.title)
                           for b in books):
                        raise Conflict('Existing TPB has different boundaries; review before importing')
                    key, rev = save_book(db, definition), 1
                db.execute("""INSERT OR REPLACE INTO tpb_imports(book_id,revision,path,stamp)
                              VALUES (?,?,?,?)""", (key, rev, str(path), json.dumps(version)))
                db.execute("""INSERT OR REPLACE INTO tpb_jobs(book_id,revision,action,status,total)
                              VALUES (?,?,'import','queued',?)""", (key, rev, len(definition.issues)))
                queued.append(key)
            except BaseException:
                db.execute('ROLLBACK TO pullbox_candidate')
                raise
            finally:
                db.execute('RELEASE pullbox_candidate')
        except (OSError, RuntimeError, KeyError, TypeError, ValueError, BadZipFile, Conflict, ET.ParseError) as exc:
            # Other series' old, unindexed CBZs are not useful diagnostics.
            if folder in path.parents or isinstance(exc, Conflict):
                if len(skipped) < 25:
                    skipped.append(dict(file=path.name, reason=str(exc)[:160] or 'Invalid index'))
    db.connection.commit()
    if queued:
        _start(db_path(db))
    return {'queued': queued, 'skipped': skipped, 'limited': limited}


def adopt(db, job, book, root, progress):
    """Run in the existing single-writer worker. Copy exactly; never delete."""
    from backend.features.tpb.worker import _register
    key, rev = job['book_id'], job['revision']
    record = db.execute('SELECT * FROM tpb_imports WHERE book_id=? AND revision=?',
                        (key, rev)).fetchone()
    volume = db.execute('SELECT id FROM volumes WHERE comicvine_id=?',
                        (book['series_cv'],)).fetchone()
    if not record or not volume:
        raise ValueError('Import source or parent series missing')
    title, series_cv, _, library = _location(db, volume[0])
    path = Path(record['path'])
    version = json.loads(record['stamp'])
    if archive.stamp(path) != version:
        raise ValueError('Pullbox archive changed; run import again')
    original = archive.inspect_source(path, library)
    ids = book['issues']
    if list(original.entries) != ids or original.version != version:
        raise ValueError('Index differs from the saved reading order')
    # Keep the original archive verbatim, including its optional cover and XML.
    with archive.temporary(root) as (partial, target):
        with archive._open_library_file(path, library) as source:
            shutil.copyfileobj(source, target, length=1024*1024)
        target.flush()
        os.fsync(target.fileno())
        target.close()
        with partial.open('rb') as handle:
            if archive.checksum(handle) != original.sha:
                raise ValueError('Pullbox archive changed while copying')
        archive.install(partial, archive_path(root, original.sha), original.sha)
    source = archive.inspect_source(archive_path(root, original.sha), root, expected=original.sha)
    # Optional thumbnail from the explicitly indexed cover. Do not change pages.
    cover = None
    with ZipFile(source.path) as z:
        info = json.loads(z.read(archive.INDEX))
        if info.get('cover_pages') == 1:
            name = next(n for n in z.namelist() if n.startswith('000001.'))
            try:
                cover = covers.inspect_image(z.read(name))
            except ValueError:
                pass
    db.execute('SAVEPOINT pullbox_register')
    try:
        existing = db.execute('SELECT sha FROM tpb_builds WHERE book_id=? AND revision=?', (key, rev)).fetchone()
        if existing and existing[0] != source.sha:
            raise ValueError('TPB already registered with different content')
        _register(db, job, source, ids)
        if cover:
            data, w, h = cover
            sha = hashlib.sha256(data).hexdigest()
            db.execute('INSERT OR IGNORE INTO tpb_cover_assets VALUES (?,?)', (sha, data))
            db.execute('''INSERT OR IGNORE INTO tpb_covers
                          (book_id,revision,isbn,sha,width,height,source) VALUES (?,?,?,?,?,?,?)''',
                       (key, rev, book['isbn'], sha, w, h, 'Pullbox archive'))
    except BaseException:
        db.execute('ROLLBACK TO pullbox_register')
        raise
    finally:
        db.execute('RELEASE pullbox_register')
    publication.publish(db, book, source, root, adopted=path)
    db.execute('DELETE FROM tpb_imports WHERE book_id=? AND revision=?', (key, rev))
    progress(len(ids))
