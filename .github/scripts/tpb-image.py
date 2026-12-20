"""Smoke test inside the candidate container without a mounted database."""

import sys
import tempfile

from flask import Flask

from backend.internals.db import close_db, get_db, set_db_location, setup_db
from backend.internals.settings import Settings
from frontend.api import api

app = Flask(__name__)
app.register_blueprint(api, url_prefix='/api')
app.teardown_appcontext(close_db)
app.testing = True
with tempfile.TemporaryDirectory() as root:
    set_db_location(root)
    with app.app_context():
        setup_db()
        assert get_db().execute('SELECT count(*) FROM tpb_books').exists() == 0
        key = Settings().sv.api_key
    result = app.test_client().get('/api/system/about', query_string={'api_key': key})
    assert result.status_code == 200
    about = result.json['result']
    assert about['version'] and about['commit'] == sys.argv[1]
    print(about['version'], about['commit'])
