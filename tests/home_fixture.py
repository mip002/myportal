"""Transport isolated browser requests to a disposable Flask test client over stdin."""
import base64
import json
import sys
import os
from test_dot_admin import AdminAuth, OWNER


AdminAuth.setUpClass()
fixture = AdminAuth("test_browser_csrf_still_applies")
try:
    fixture.setUp()
    fixture.seed_categories()
    fixture.portal.EXTENSION = os.environ["TEST_EXTENSION_ORIGIN"]
    fixture.portal.START_PAGE = fixture.portal.bundled_start()
    for line in sys.stdin:
        req = json.loads(line)
        headers = {**OWNER, **req.get("headers", {})}
        reply = fixture.p.open(req["path"], method=req["method"], headers=headers, data=req.get("body"))
        print(json.dumps(dict(status=reply.status_code, headers=dict(reply.headers),
                              body=base64.b64encode(reply.data).decode())), flush=True)
finally:
    fixture.doCleanups()
    AdminAuth.doClassCleanups()
