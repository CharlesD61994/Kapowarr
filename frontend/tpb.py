"""TPB endpoints registered on the authenticated Kapowarr API."""

from flask import request

from backend.features.tpb.books import Conflict
from backend.features.tpb.boundaries import boundaries, export_map
from backend.features.tpb.service import manual_book, shelf
from backend.internals.db import get_db


def register_tpb(api, auth, return_api):
    base = '/volumes/<int:volume_id>/tpbs'

    @api.route(base + '/boundaries', methods=['GET', 'POST', 'PUT'],
               defaults={'mapping': True})
    @api.route(base, methods=['GET', 'POST'])
    @api.route(base + '/preview', methods=['POST'], defaults={'preview': True})
    @api.route(base + '/<int:book_id>', methods=['GET', 'PUT'])
    @auth
    def api_tpbs(volume_id, book_id=None, preview=False, mapping=False):
        db = get_db()
        try:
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
        except LookupError as exc:
            return return_api({}, str(exc), 404)
        except ValueError as exc:
            return return_api({}, str(exc), 400)
        except Conflict as exc:
            return return_api({}, str(exc), 409)
