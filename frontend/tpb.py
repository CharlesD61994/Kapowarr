"""TPB endpoints registered on the authenticated Kapowarr API."""

from flask import request

from backend.features.tpb.books import Conflict
from backend.features.tpb.service import manual_book, shelf
from backend.internals.db import get_db


def register_tpb(api, auth, return_api):
    base = '/volumes/<int:volume_id>/tpbs'

    @api.route(base, methods=['GET', 'POST'])
    @api.route(base + '/preview', methods=['POST'], defaults={'preview': True})
    @api.route(base + '/<int:book_id>', methods=['GET', 'PUT'])
    @auth
    def api_tpbs(volume_id, book_id=None, preview=False):
        db = get_db()
        try:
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
