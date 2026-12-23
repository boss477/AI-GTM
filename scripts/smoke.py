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


def post(path: str, body: dict[str, object] | None = None) -> dict[str, object]:
    data = json.dumps(body).encode() if body else None
    sent = {**headers, "Content-Type": "application/json"} if body else headers
    request = urllib.request.Request(base + path, data=data, method="POST", headers=sent)
    return json.load(client.open(request, timeout=5))


def latest() -> dict[str, str]:
    return json.load(client.open(base + "/api/state", timeout=3))["plans"][-1]


outreach = post("/api/plans", {"kind": "outreach"})["id"]
for action in ("approve", "execute"):
    post(f"/api/plans/{outreach}/{action}")
message = post(f"/api/plans/{outreach}/messages", {"lead": 0, "step": 0, "connector": "gmail"})
for action in ("approve", "execute"):
    post(f"/api/plans/{message['id']}/{action}")
assert json.loads(latest()["result"])["delivered"] is False
post("/api/plans", {"kind": "attack"})
assert latest()["status"] == "blocked_injection"
assert json.load(client.open(base + "/api/state", timeout=3))["audit_chain"]["valid"]
print("Container smoke passed: approval enforced; PDF downloaded; dry run and injection block work")
