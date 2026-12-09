#!/usr/bin/env python3
"""Version tags and releases for GitLab CI jobs. Standard library only (python3 3.8+).

Every push to the default branch gets the next vMAJOR.MINOR.PATCH: the patch goes up by
default, and a "minor" or "major" label on the merged merge request bumps that part
instead. The first version is v0.1.0. Release files go to the project's generic package
registry (package "builds", version = the tag) and are linked from the release.

  version [--prefix v] [--existing-only]
      Print this commit's tag if it has one (a re-run keeps its version), else the next
      one. --existing-only prints nothing for a commit with no tag.
  tag [--prefix v]
      As version, then create the release (and with it the tag) at this commit if it is
      new. Prints the tag.
  publish --tag T [--skip-existing] [--link NAME ... | --upload-only] FILE...
      Upload each FILE, then link the files from release T, creating it at this commit if
      it is missing: a new release has its files from the start. By default every file
      is linked; with --link only those names are, and with --upload-only none (the
      release is left alone). --skip-existing leaves out files the package already has.
  download --tag T --out DIR NAME
      Download NAME of release T into DIR. Exits 1 if there is no such file.
  tags [--prefix v]
      Print the vX.Y.Z tags with that prefix, newest first.

The job's own CI variables say where: CI_API_V4_URL, CI_PROJECT_ID, CI_COMMIT_SHA,
CI_PROJECT_URL and, to sign in, CI_JOB_TOKEN (or GITLAB_TOKEN, a token with api scope).
--project PATH works on another project instead (its CI/CD job token allowlist must
include this one).
"""
import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

PACKAGE = "builds"


class Gitlab:
    def __init__(self, api, project, token=None, job_token=None):
        self.api = api.rstrip("/")
        self.project = urllib.parse.quote(str(project), safe="")
        self.token, self.job_token = token, job_token

    def headers(self):
        if self.token:
            return {"PRIVATE-TOKEN": self.token}
        if self.job_token:
            return {"JOB-TOKEN": self.job_token}
        return {}

    def request(self, method, path, body=None, data=None, length=None, ok404=False, raw=False):
        """JSON from the project's `path` (None for a 404 when ok404), or the response if raw."""
        url = path if path.startswith("http") else f"{self.api}/projects/{self.project}/{path}"
        headers = {"User-Agent": "ymg-ci", **self.headers()}
        if body is not None:
            data = json.dumps(body).encode()
            headers["Content-Type"] = "application/json"
        if length is not None:
            headers["Content-Length"] = str(length)
            headers["Content-Type"] = "application/octet-stream"
        req = urllib.request.Request(url, data=data, method=method, headers=headers)
        try:
            resp = urllib.request.urlopen(req, timeout=600)
        except urllib.error.HTTPError as e:
            if ok404 and e.code == 404:
                return None
            raise SystemExit(f"{method} {url} failed: {e.code} {e.read().decode(errors='replace')[:500]}")
        if raw:
            return resp
        with resp:
            text = resp.read()
            return json.loads(text) if text else None

    def pages(self, path):
        sep = "&" if "?" in path else "?"
        page = "1"
        while page:
            resp = self.request("GET", f"{path}{sep}per_page=100&page={page}", raw=True)
            with resp:
                yield from json.loads(resp.read())
                page = resp.headers.get("X-Next-Page", "")

    def file_url(self, tag, name):
        q = urllib.parse.quote
        return f"{self.api}/projects/{self.project}/packages/generic/{PACKAGE}/{q(tag, safe='')}/{q(name, safe='')}"


# --- Picking the version -------------------------------------------------------------

def tag_re(prefix):
    return re.compile(re.escape(prefix) + r"(\d+)\.(\d+)\.(\d+)")


def version_tags(gl, prefix):
    """{tag name: commit sha} of this prefix's vX.Y.Z tags."""
    q = urllib.parse.quote("^" + prefix)
    tags = {}
    for t in gl.pages(f"repository/tags?search={q}"):
        if tag_re(prefix).fullmatch(t["name"]):
            tags[t["name"]] = (t.get("commit") or {}).get("id") or t.get("target")
    return tags


def newest_first(names, prefix):
    key = lambda n: tuple(int(x) for x in tag_re(prefix).fullmatch(n).groups())
    return sorted(names, key=key, reverse=True)


def merged_requests(gl, sha):
    """The merged merge requests that brought this commit in ([] if GitLab won't say)."""
    try:
        mrs = gl.request("GET", f"repository/commits/{sha}/merge_requests", ok404=True) or []
    except SystemExit as e:  # (an older GitLab may refuse this to a job token: bump the patch)
        print(f"warning: could not read the merge request labels: {e}", file=sys.stderr)
        return []
    return [m for m in mrs if m.get("state") == "merged"]


def next_version(latest, labels, prefix):
    if latest is None:
        return f"{prefix}0.1.0"
    major, minor, patch = (int(x) for x in tag_re(prefix).fullmatch(latest).groups())
    labels = {label.lower() for label in labels}
    if "major" in labels:
        return f"{prefix}{major + 1}.0.0"
    if "minor" in labels:
        return f"{prefix}{major}.{minor + 1}.0"
    return f"{prefix}{major}.{minor}.{patch + 1}"


def pick_version(gl, sha, prefix, existing_only=False):
    """(tag, is it new)."""
    tags = version_tags(gl, prefix)
    for name in newest_first([n for n, s in tags.items() if s == sha], prefix):
        return name, False
    if existing_only:
        return None, False
    latest = next(iter(newest_first(tags, prefix)), None)
    labels = [label for m in merged_requests(gl, sha) for label in m.get("labels", [])]
    return next_version(latest, labels, prefix), True


# --- Releases ------------------------------------------------------------------------

def notes(gl, sha, tag, prefix, project_url):
    """The release's description: the merge requests (or the commit) it brings in."""
    lines = [f"- {m['title']} ({m.get('reference') or '!' + str(m['iid'])})" for m in merged_requests(gl, sha)]
    if not lines:
        title = os.environ.get("CI_COMMIT_TITLE") or sha[:12]
        lines = [f"- {title}"]
    older = [t for t in newest_first(version_tags(gl, prefix), prefix) if t != tag]
    if older and project_url:
        lines.append(f"\n**Changes:** {project_url}/-/compare/{older[0]}...{tag}")
    return "\n".join(lines)


def get_release(gl, tag):
    return gl.request("GET", f"releases/{urllib.parse.quote(tag, safe='')}", ok404=True)


def create_release(gl, tag, ref, description, links=()):
    body = {"tag_name": tag, "name": tag, "ref": ref, "description": description}
    if links:
        body["assets"] = {"links": [{"name": n, "url": u, "link_type": "package"} for n, u in links]}
    gl.request("POST", "releases", body=body)
    print(f"Created release {tag} at {ref}", file=sys.stderr)


def upload(gl, tag, path, skip_existing=False):
    path = Path(path)
    url = gl.file_url(tag, path.name)
    if skip_existing and gl.request("HEAD", url, ok404=True, raw=True) is not None:
        print(f"{path.name} is already uploaded", file=sys.stderr)
        return url
    size = path.stat().st_size
    with open(path, "rb") as f:
        gl.request("PUT", url, data=f, length=size)
    print(f"Uploaded {path.name} ({size / 1e6:.1f} MB)", file=sys.stderr)
    return url


def publish(gl, tag, files, ref, description_fn, link_names=None, skip_existing=False, upload_only=False):
    links = []
    for f in files:
        url = upload(gl, tag, f, skip_existing)
        if link_names is None or Path(f).name in link_names:
            links.append((Path(f).name, url))
    if upload_only:
        return
    release = get_release(gl, tag)
    if release is None:
        create_release(gl, tag, ref, description_fn(), links)
        return
    have = {link["name"] for link in release.get("assets", {}).get("links", [])}
    for name, url in links:
        if name not in have:
            gl.request("POST", f"releases/{urllib.parse.quote(tag, safe='')}/assets/links",
                       body={"name": name, "url": url, "link_type": "package"})
    print(f"Release {tag}: linked {', '.join(n for n, _ in links) or 'nothing'}", file=sys.stderr)


def download(gl, tag, name, out):
    resp = gl.request("GET", gl.file_url(tag, name), ok404=True, raw=True)
    if resp is None:
        return False
    Path(out).mkdir(parents=True, exist_ok=True)
    with resp, open(Path(out) / name, "wb") as f:
        while chunk := resp.read(1 << 20):
            f.write(chunk)
    return True


# --- Command line --------------------------------------------------------------------

def from_env(project=None):
    env = os.environ
    api = env.get("CI_API_V4_URL") or sys.exit("CI_API_V4_URL is not set (run this in a GitLab CI job)")
    return Gitlab(api, project or env.get("CI_PROJECT_ID") or sys.exit("CI_PROJECT_ID is not set"),
                  token=env.get("GITLAB_TOKEN"), job_token=env.get("CI_JOB_TOKEN"))


def main(argv=None):
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--project", help="another project's path or id (default: this job's)")
    p.add_argument("--sha", default=os.environ.get("CI_COMMIT_SHA"), help="default: CI_COMMIT_SHA")
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("version")
    v.add_argument("--prefix", default="v")
    v.add_argument("--existing-only", action="store_true")
    t = sub.add_parser("tag")
    t.add_argument("--prefix", default="v")
    u = sub.add_parser("publish")
    u.add_argument("--tag", required=True)
    u.add_argument("--prefix", default=None, help="the tag's prefix, for the notes (default: from the tag)")
    u.add_argument("--skip-existing", action="store_true")
    u.add_argument("--link", action="append", help="link only these file names (repeatable)")
    u.add_argument("--upload-only", action="store_true", help="upload, link nothing")
    u.add_argument("files", nargs="+")
    d = sub.add_parser("download")
    d.add_argument("--tag", required=True)
    d.add_argument("--out", required=True)
    d.add_argument("name")
    ts = sub.add_parser("tags")
    ts.add_argument("--prefix", default="v")
    a = p.parse_args(argv)

    gl = from_env(a.project)
    project_url = os.environ.get("CI_PROJECT_URL", "") if not a.project else ""
    if a.cmd in ("version", "tag", "publish") and not a.sha:
        sys.exit("No commit: set CI_COMMIT_SHA or pass --sha")
    if a.cmd == "version":
        tag, _ = pick_version(gl, a.sha, a.prefix, a.existing_only)
        if tag:
            print(tag)
    elif a.cmd == "tag":
        tag, new = pick_version(gl, a.sha, a.prefix)
        if new or get_release(gl, tag) is None:
            create_release(gl, tag, a.sha, notes(gl, a.sha, tag, a.prefix, project_url))
        else:
            print(f"{a.sha} is already {tag}", file=sys.stderr)
        print(tag)
    elif a.cmd == "publish":
        prefix = a.prefix if a.prefix is not None else re.match(r"^(.*?)\d", a.tag).group(1)
        publish(gl, a.tag, a.files, a.sha, lambda: notes(gl, a.sha, a.tag, prefix, project_url),
                set(a.link) if a.link else None, a.skip_existing, a.upload_only)
    elif a.cmd == "download":
        if not download(gl, a.tag, a.name, a.out):
            print(f"{a.tag} has no {a.name}", file=sys.stderr)
            return 1
    elif a.cmd == "tags":
        for name in newest_first(version_tags(gl, a.prefix), a.prefix):
            print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
