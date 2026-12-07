"""Disabled review-only reference. Use only from reviewed protected workflow source."""
from datetime import datetime, timezone
import http.client
import json
import os
from pathlib import Path
import re
import sys
import uuid

DRAFT_ONLY = True
REPO = "yusuf38bcs-oss/yusuf38bcs-oss.github.io"
OWNER = "yusuf38bcs-oss"
PROJECT = "yusuf38bcs-oss-github-io"
ACCOUNT = "13e317d6883a0f258ad7ed490699f849"
SHA_FIELDS = ("VERIFIER_SHA", "BASE_SHA", "HEAD_SHA", "TREE_SHA")

class Hold(Exception):
    pass

def require(ok, label):
    if not ok:
        raise Hold(label)

def approved_binding(env):
    keys = (*SHA_FIELDS, "PR_NUMBER", "APPROVAL_REF")
    b = {k:env.get("APPROVED_"+k, "") for k in keys}
    require(all(re.fullmatch(r"[0-9a-f]{40}",b[k]) for k in SHA_FIELDS), "approved SHA binding missing or invalid")
    require(b["VERIFIER_SHA"] == b["BASE_SHA"], "same-repository workflow and base must match")
    require(re.fullmatch(r"[1-9][0-9]{0,8}", b["PR_NUMBER"]) is not None, "approved PR number missing")
    require(re.fullmatch(r"[A-Za-z0-9_.:-]{8,128}", b["APPROVAL_REF"]) is not None, "approval reference missing or invalid")
    return b

def get_json(host, path, token):
    require(host in {"api.github.com", "api.cloudflare.com"}, "unexpected API host")
    c = http.client.HTTPSConnection(host, timeout=20)
    try:
        c.request("GET", path, headers={"Authorization": "Bearer " + token,
                  "Accept": "application/json", "User-Agent": "LBFL-IELTS-preview-verifier"})
        r = c.getresponse()
        require(r.status == 200, f"{host} returned HTTP {r.status}")
        data = r.read(1048577)
        require(len(data) <= 1048576, "oversized provider response")
        return json.loads(data)
    finally:
        c.close()

def check_pr(pr, ref, commit, binding):
    BASE, HEAD, TREE = (binding[k] for k in ("BASE_SHA", "HEAD_SHA", "TREE_SHA"))
    require(ref["object"]["sha"] == BASE, "protected main has advanced")
    require(pr["state"] == "open" and pr["base"]["ref"] == "main", "not an open main-target PR")
    require(pr["base"]["repo"]["full_name"] == pr["head"]["repo"]["full_name"] == REPO,
            "PR repository mismatch")
    require(pr["base"]["sha"] == BASE and pr["head"]["sha"] == HEAD, "PR base/head mismatch")
    require(commit["sha"] == HEAD and commit["tree"]["sha"] == TREE, "candidate tree mismatch")

def check_provider(body, expected_uuid, head):
    require(body["success"] is True, "provider returned failure")
    d = body["result"]
    require(d["id"] == expected_uuid and d["project_name"] == PROJECT, "wrong deployment/project")
    require(d["environment"] == "preview", "not a preview")
    stage = d["latest_stage"]
    require(stage["name"] == "deploy" and stage["status"] == "success", "preview not deployed successfully")
    m = d["deployment_trigger"]["metadata"]
    require(m["commit_hash"] == head and m["commit_dirty"] is False, "not the approved clean exact head")
    short = d["short_id"]
    require(re.fullmatch(r"[a-z0-9]{8}", short) is not None, "missing verified deployment short ID")
    canonical = f"https://{short}.{PROJECT}.pages.dev"
    require(d["url"] in (canonical, canonical + "/"), "not the canonical deployment-specific URL")
    return canonical

def gate_context(e, binding):
    require(e.get("GITHUB_REPOSITORY") == REPO, "wrong repository")
    require(e.get("GITHUB_REF") == "refs/heads/main" and e.get("GITHUB_REF_PROTECTED") == "true",
            "protected main required")
    require(e.get("GITHUB_EVENT_NAME") == "workflow_dispatch" and e.get("GITHUB_RUN_ATTEMPT") == "1",
            "only the first manual run is allowed")
    require(e.get("GITHUB_ACTOR") == e.get("GITHUB_TRIGGERING_ACTOR") == OWNER, "owner dispatch required")
    sha = e.get("GITHUB_SHA", "")
    require(re.fullmatch(r"[0-9a-f]{40}", sha) is not None and sha == binding["VERIFIER_SHA"], "unapproved protected source SHA")
    pr = binding["PR_NUMBER"]
    dep = e.get("INPUT_DEPLOYMENT_ID", "")
    require(str(uuid.UUID(dep)) == dep, "invalid deployment UUID")
    return pr, dep, sha

def main():
    require(not DRAFT_ONLY, "review-only draft; no provider call allowed")
    binding = approved_binding(os.environ)
    pr, dep, sha = gate_context(os.environ, binding)
    BASE, HEAD, TREE = (binding[k] for k in ("BASE_SHA", "HEAD_SHA", "TREE_SHA"))
    gh = os.environ.pop("GH_READ_TOKEN", "")
    cf = os.environ.pop("LBFL_IELTS_PAGES_READ_TOKEN", "")
    require(gh and cf, "required read-only identities unavailable")
    pre = "/repos/" + REPO
    def reread():
        check_pr(get_json("api.github.com", f"{pre}/pulls/{pr}", gh),
                 get_json("api.github.com", f"{pre}/git/ref/heads/main", gh),
                 get_json("api.github.com", f"{pre}/git/commits/{HEAD}", gh), binding)
    reread()
    data = get_json("api.cloudflare.com", f"/client/v4/accounts/{ACCOUNT}/pages/projects/{PROJECT}/deployments/{dep}", cf)
    url = check_provider(data, dep, HEAD)
    reread()
    receipt = {"schema":"lbfl.ielts.preview.v1","repository":REPO,"target":"main","base":BASE,
               "head":HEAD,"tree":TREE,"project":PROJECT,"deployment_id":dep,"url":url,
               "verified_utc":datetime.now(timezone.utc).isoformat(),"environment":"preview",
               "provider_status":"success","commit_dirty":False,"pr_number":int(pr),
               "trusted_workflow_sha":sha,"github_run_id":os.environ["GITHUB_RUN_ID"],
               "approval_record_ref":binding["APPROVAL_REF"]}
    with Path("unsigned-preview-receipt.json").open("x", encoding="utf-8") as f:
        f.write(json.dumps(receipt, sort_keys=True, indent=2) + "\n")

if __name__ == "__main__":
    try:
        main()
    except Hold as exc:
        sys.exit(f"HOLD: {exc}")
    except (OSError, ValueError, TypeError, KeyError, http.client.HTTPException):
        sys.exit("HOLD: malformed input or provider read failed; no receipt issued")

