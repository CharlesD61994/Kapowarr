"""TPB endpoints registered on the authenticated Kapowarr API."""

from io import BytesIO
import json

from flask import request, send_file

from backend.features.tpb import catalog, covers, migration, komga, publication
from backend.base.definitions import KapowarrException

from backend.features.tpb.books import Conflict, read_books
from backend.features.tpb.boundaries import boundaries, export_map
from backend.features.tpb.library import resolve
from backend.features.tpb.service import _series, manual_book, shelf, resolve_extra
from backend.features.tpb.storage import archive_path, builds, jobs, private_root, locate, recovered_path
from backend.features.tpb.worker import enqueue
from backend.internals.db import get_db


def register_tpb(api, auth, return_api):
    base = '/volumes/<int:volume_id>/tpbs'

    @api.route(base + '/reading-order', methods=['GET','PUT'], defaults={'action': 'reading-order'})
    @api.route(base + '/import-pullbox', methods=['POST'], defaults={'action': 'import-pullbox'})
    @api.route(base + '/isbn', methods=['POST'], defaults={'action': 'isbn'})
    @api.route(base + '/<int:book_id>/resolve-extra', methods=['POST'], defaults={'action': 'resolve-extra'})
    @api.route(base + '/<int:book_id>/cover', methods=['GET', 'POST', 'PUT'], defaults={'action': 'cover'})
    @api.route(base + '/jobs', methods=['GET'], defaults={'action': 'jobs'})
    @api.route(base + '/assemble', methods=['POST'], defaults={'action': 'assemble'})
    @api.route(base + '/<int:book_id>/<any(check,assemble,disassemble,publish):action>', methods=['POST'])
    @api.route(base + '/<int:book_id>/retire', methods=['GET','POST'], defaults={'action': 'retire'})
    @api.route(base + '/<int:book_id>/archive', methods=['GET'], defaults={'action': 'file'})
    @api.route(base + '/<int:book_id>/archive/<int:cv>', methods=['GET'], defaults={'action': 'file'})
    @api.route(base + '/boundaries', methods=['GET', 'POST', 'PUT'],
               defaults={'mapping': True})
    @api.route(base, methods=['GET', 'POST'])
    @api.route(base + '/preview', methods=['POST'], defaults={'preview': True})
    @api.route(base + '/<int:book_id>', methods=['GET', 'PUT'])
    @auth
    def api_tpbs(volume_id, book_id=None, preview=False, mapping=False, action=None, cv=None):
        db = get_db()
        try:
            if action == 'reading-order':
                return return_api(komga.reading_order(db, volume_id) if request.method in ('GET','HEAD')
                                  else komga.set_placement(db, volume_id, request.get_json(silent=True)))
            if action == 'resolve-extra':
                return return_api(resolve_extra(db, volume_id, book_id, request.get_json(silent=True)))
            if action == 'import-pullbox':
                return return_api(migration.enqueue_import(db, volume_id), code=202)
            if action == 'isbn':
                data = request.get_json(silent=True)
                if not isinstance(data, dict) or set(data) != {'isbn'}:
                    raise ValueError('Enter an ISBN')
                result = catalog.propose(db, volume_id, data['isbn'])
                matches = [m for c in result['candidates'] for r in c['refs'] for m in r['matches']]
                items = resolve(db, (m['comicvine_id'] for m in matches))
                for match in matches:
                    item = items[match['comicvine_id']]
                    match.update({k: item.get(k) for k in
                                  ('owned', 'upcoming', 'release_date', 'release_date_kind', 'title')})
                return return_api(result)
            if action == 'cover':
                if request.method in ('GET', 'HEAD'):
                    return send_file(BytesIO(covers.current(db, volume_id, book_id)),
                                     mimetype='image/jpeg', max_age=0), 200
                if request.method == 'POST':
                    data = request.get_json(silent=True) or {}
                    if isinstance(data, dict) and set(data) == {'image'}:
                        return return_api(covers.upload(db, volume_id, book_id, data['image']))
                    if not isinstance(data, dict) or set(data) - {'isbn'}:
                        raise ValueError('Enter an ISBN or search by title')
                    return return_api(covers.preview(db, volume_id, book_id, data.get('isbn')))
                return return_api(covers.select(db, volume_id, book_id, request.get_json(silent=True)))
            if action == 'jobs':
                return return_api(jobs(db, _series(db, volume_id)))
            if action == 'retire':
                if request.method in ('GET','HEAD'):
                    books = read_books(db, _series(db, volume_id), book_id)
                    if not books:
                        raise LookupError('No TPB found')
                    if db.execute("SELECT 1 FROM tpb_jobs WHERE book_id=? AND status IN ('queued','running')",
                                  (book_id,)).fetchone():
                        raise Conflict('TPB operation already in progress')
                    return return_api(publication.review_retained(db, books[0]))
                data = request.get_json(silent=True)
                if not isinstance(data, dict) or set(data) != {'approvals'}:
                    raise ValueError('Review and confirm individual issue files first')
                return return_api(enqueue(db, volume_id, book_id, action, data['approvals']), code=202)
            if action == 'file':
                build = builds(db, _series(db, volume_id)).get(book_id)
                if not build or not (build['verified'] if cv is None else cv in build['recovered']):
                    raise LookupError('No verified archive')
                root = private_root(db)
                if cv is None:
                    path = locate(db, build['sha256'], root)
                else:
                    record = db.execute('SELECT a.recovered FROM tpb_builds a JOIN tpb_books b '
                                        'ON a.book_id=b.id AND a.revision=b.revision WHERE b.id=?',
                                        (book_id,)).fetchone()
                    path = recovered_path(root, build['sha256'], cv, json.loads(record[0])[str(cv)])
                return send_file(path, as_attachment=True, download_name=(
                    f'tpb-{book_id}.cbz' if cv is None else f'issue-{cv}.cbz')), 200
            if action:
                return return_api(enqueue(db, volume_id, book_id, action), code=202)
            if mapping:
                if request.method in ('GET', 'HEAD'):
                    return return_api(export_map(db, volume_id))
                if request.content_length and request.content_length > 4 * 1024**2:
                    return return_api({}, 'Map exceeds 4 MiB', 413)
                data = request.get_json(silent=True)
                if request.method == 'POST':
                    return return_api(boundaries(db, volume_id, data))
                if not isinstance(data, dict) or not data.get('token'):
                    raise ValueError('Preview required')
                return return_api(boundaries(db, volume_id, data.get('map'), data['token']))
            if request.method in ('GET', 'HEAD'):
                books = shelf(db, volume_id, book_id)
                return return_api(books if book_id is None else books[0])
            book = manual_book(db, volume_id, request.get_json(silent=True),
                               preview=preview, book_id=book_id)
            return return_api(book, code=201 if not preview and book_id is None else 200)
        except KapowarrException as exc:
            return return_api(**exc.api_response)
        except LookupError as exc:
            return return_api({}, str(exc), 404)
        except ValueError as exc:
            return return_api({}, str(exc), 400)
        except Conflict as exc:
            return return_api({}, str(exc), 409)

