"""Exercise the running container's approval flow with only the standard library."""

import http.cookiejar
import json
import re
import time
import urllib.error
import urllib.request

client = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
base = "http://127.0.0.1:5000"
for _attempt in range(30):
    try:
        page = client.open(base + "/", timeout=2).read().decode()
        break
    except (urllib.error.URLError, TimeoutError):
        time.sleep(1)
else:
    raise SystemExit("Demo did not start")
match = re.search(r'name="csrf-token" content="([a-f0-9]+)"', page)
assert match
headers = {"X-CSRF-Token": match.group(1)}
state = json.load(client.open(base + "/api/state", timeout=3))
for plan in state["plans"]:
    url = base + f"/api/plans/{plan['id']}"
    try:
        client.open(urllib.request.Request(url + "/execute", method="POST", headers=headers))
        raise AssertionError("Execution bypassed approval")
    except urllib.error.HTTPError as exc:
        assert exc.code == 409
    for action in ("approve", "execute"):
        response = client.open(
            urllib.request.Request(url + "/" + action, method="POST", headers=headers), timeout=5
        )
        assert response.status == 200
    if plan["kind"] == "invoice":
        assert client.open(url + "/invoice.pdf", timeout=3).read().startswith(b"%PDF-")
print("Container smoke passed: approval enforced for all three agents; PDF downloaded")
