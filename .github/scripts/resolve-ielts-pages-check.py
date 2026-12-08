#!/usr/bin/env python3
"""Resolve one exact Pages deployment from GitHub Checks, without a Pages credential."""
import json
import os
import re
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

REPO = "yusuf38bcs-oss/yusuf38bcs-oss.github.io"
CHECK = "Cloudflare Pages"
APP = 85455
ACCOUNT = "13e317d6883a0f258ad7ed490699f849"
PROJECT = "yusuf38bcs-oss-github-io"
SHA = re.compile(r"[0-9a-f]{40}")
UUID = r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}"
STATUS = "HOLD_PREVIEW_CHECK_INVALID"

class Hold(ValueError):
    pass

class Pending(Hold):
    pass

class Links(HTMLParser):
    def __init__(self):
        super().__init__()
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self.hrefs.extend(v for k, v in attrs if k == "href" and isinstance(v, str))

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

def get(url, headers=None):
    return build_opener(NoRedirect).open(Request(url, headers=headers or {}), timeout=12)

def evidence(payload, head):
    if not SHA.fullmatch(head):
        raise Hold("HOLD_INVALID_CANDIDATE_SHA")
    if not isinstance(payload, dict) or not isinstance(payload.get("check_runs"), list):
        raise Hold(STATUS)
    rows = payload["check_runs"]
    if type(payload.get("total_count")) is not int or payload["total_count"] != len(rows):
        raise Hold("HOLD_INCOMPLETE_CHECK_LIST")
    named = [r for r in rows if isinstance(r, dict) and r.get("name") == CHECK]
    if not named:
        raise Pending("HOLD_PROVIDER_CHECK_NOT_FOUND")
    if len(named) != 1:
        raise Hold("HOLD_AMBIGUOUS_PROVIDER_CHECK")
    row = named[0]
    if not isinstance(row.get("app"), dict) or row["app"].get("id") != APP:
        raise Hold("HOLD_UNEXPECTED_CHECK_ISSUER")
    if row.get("head_sha") != head:
        raise Hold("HOLD_DEPLOYMENT_SHA_MISMATCH")
    if row.get("status") != "completed":
        raise Pending("HOLD_PROVIDER_CHECK_PENDING")
    if row.get("conclusion") != "success":
        raise Hold("HOLD_PREVIEW_NOT_SUCCESSFUL")
    if type(row.get("id")) is not int or row["id"] <= 0:
        raise Hold(STATUS)
    details_text = row.get("details_url")
    if not isinstance(details_text, str):
        raise Hold(STATUS)
    details = urlsplit(details_text)
    if (details.scheme, details.netloc, details.path, details.fragment) != (
        "https", "dash.cloudflare.com", "/", ""
    ):
        raise Hold("HOLD_WRONG_DEPLOYMENT_DETAILS_ORIGIN")
    query = parse_qs(details.query, keep_blank_values=True, strict_parsing=True, max_num_fields=4)
    prefix = f"/{ACCOUNT}/pages/view/{PROJECT}/"
    dest = query.get("to", [])
    if set(query) != {"to"} or len(dest) != 1 or not dest[0].startswith(prefix):
        raise Hold("HOLD_WRONG_PAGES_PROJECT")
    deployment = dest[0][len(prefix):]
    if not re.fullmatch(UUID, deployment):
        raise Hold("HOLD_INVALID_DEPLOYMENT_UUID")
    origin = f"https://{deployment[:8]}.{PROJECT}.pages.dev"
    summary = row.get("output")
    if not isinstance(summary, dict) or not isinstance(summary.get("summary"), str):
        raise Hold(STATUS)
    links = Links()
    links.feed(summary["summary"])
    if origin not in links.hrefs:
        raise Hold("HOLD_IMMUTABLE_PREVIEW_URL_NOT_ATTESTED")
    return {"head_sha": head, "app_id": APP, "check_id": row["id"],
            "deployment_uuid": deployment, "preview_origin": origin}

def main():
    out = Path(os.environ.get("EVIDENCE_DIR", "ielts-typography-browser-report"))
    out.mkdir(parents=True, exist_ok=True)
    issue = out / "preview-resolution.json"
    stage = "access" if sys.argv[1:] == ["--probe-access"] else "identity"
    if stage == "access":
        issue = out / "preview-access.json"
    try:
        if stage == "access":
            origin = os.environ.get("PAGES_URL", "")
            if not re.fullmatch(r"https://[0-9a-f]{8}\." + re.escape(PROJECT) + r"\.pages\.dev", origin):
                raise Hold("HOLD_ACCESS_ORIGIN_NOT_PINNED")
            try:
                with get(origin + "/ielts/") as response:
                    if response.status != 200 or response.headers.get_content_type() != "text/html":
                        raise Hold("HOLD_PREVIEW_ACCESS_OR_CONTENT_UNVERIFIED")
                    if b"ielts-hub" not in response.read(512 * 1024):
                        raise Hold("HOLD_PREVIEW_ACCESS_OR_CONTENT_UNVERIFIED")
            except HTTPError as exc:
                if exc.code in (301, 302, 303, 307, 308, 401, 403):
                    raise Hold("HOLD_PREVIEW_ACCESS_REQUIRED_OR_REDIRECT") from None
                raise Hold("HOLD_PREVIEW_HTTP_UNAVAILABLE") from None
            except (URLError, TimeoutError):
                raise Hold("HOLD_PREVIEW_HTTP_UNAVAILABLE") from None
            issue.write_text(json.dumps({"status": "PUBLIC_ROUTE_REACHED_NOT_BROWSER_PASS",
                                         "preview_origin": origin}) + "\n", encoding="utf-8")
            return
        token = os.environ.get("GH_TOKEN", "")
        head = os.environ.get("PR_HEAD_SHA", "")
        if os.environ.get("GITHUB_REPOSITORY") != REPO or not SHA.fullmatch(head):
            raise Hold("HOLD_REPOSITORY_OR_HEAD_UNVERIFIED")
        if not token:
            raise Hold("HOLD_CHECKS_READER_UNAVAILABLE")
        endpoint = f"https://api.github.com/repos/{REPO}/commits/{head}/check-runs?per_page=100&filter=latest"
        for attempt in range(30):
            try:
                with get(endpoint, {"Authorization": "Bearer " + token,
                                    "Accept": "application/vnd.github+json",
                                    "X-GitHub-Api-Version": "2026-03-10"}) as response:
                    payload = json.load(response)
                result = evidence(payload, head)
                break
            except Pending:
                if attempt == 29:
                    raise
                time.sleep(15)
            except (HTTPError, URLError, TimeoutError):
                raise Hold("HOLD_GITHUB_CHECKS_API_UNAVAILABLE") from None
        issue.write_text(json.dumps({"status": "EXACT_PREVIEW_BOUND", **result}, indent=2) + "\n",
                         encoding="utf-8")
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as output:
            for name, value in (("pages_exact_head", "true"), ("pages_url", result["preview_origin"]),
                                ("pages_deployment_id", result["deployment_uuid"]),
                                ("pages_deployed_sha", result["head_sha"])):
                output.write(f"{name}={value}\n")
    except (Hold, ValueError, KeyError) as exc:
        code = str(exc) if isinstance(exc, Hold) else STATUS
        issue.write_text(json.dumps({"status": code, "stage": stage}) + "\n", encoding="utf-8")
        print(code, file=sys.stderr)
        sys.exit(1)

if __name__ == "__main__":
    main()
