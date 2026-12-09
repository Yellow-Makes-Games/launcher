"""Tests gitlab_release.py against a small fake of the GitLab API.  python -m unittest -v"""
import json
import os
import tempfile
import threading
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import gitlab_release as gr


class Fake:
    def __init__(self):
        self.tags = {}  # name -> sha
        self.releases = {}  # tag -> {"description", "links": [...]}
        self.files = {}  # (version, name) -> bytes
        self.mrs = {}  # sha -> [mr]
        self.calls = []


def handler(fake):
    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body=None):
            data = json.dumps(body).encode() if body is not None else b""
            self.send_response(code)
            self.send_header("Content-Length", str(len(data)))
            for k, v in getattr(self, "extra", {}).items():
                self.send_header(k, v)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(data)

        def route(self):
            u = urllib.parse.urlparse(self.path)
            q = urllib.parse.parse_qs(u.query)
            parts = [urllib.parse.unquote(p) for p in u.path.split("/")]
            fake.calls.append((self.command, u.path, self.headers.get("JOB-TOKEN")))
            assert parts[1:4] == ["api", "v4", "projects"], parts
            rest = parts[5:]
            length = int(self.headers.get("Content-Length") or 0)
            body = self.rfile.read(length) if length else b""
            if rest[:2] == ["repository", "tags"]:
                term = q.get("search", [""])[0].lstrip("^")
                names = [n for n in fake.tags if n.startswith(term)]
                page, per = int(q["page"][0]), int(q["per_page"][0])
                chunk = names[(page - 1) * per: page * per]
                self.extra = {"X-Next-Page": str(page + 1) if page * per < len(names) else ""}
                return self.reply(200, [{"name": n, "commit": {"id": fake.tags[n]}} for n in chunk])
            if rest[:2] == ["repository", "commits"]:
                return self.reply(200, fake.mrs.get(rest[2], []))
            if rest[:2] == ["packages", "generic"]:
                key = (rest[3], rest[4])
                if self.command == "PUT":
                    fake.files[key] = body
                    return self.reply(201, {"message": "201 Created"})
                if key not in fake.files:
                    return self.reply(404, {"message": "404 Not Found"})
                data = fake.files[key]
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                if self.command == "GET":
                    self.wfile.write(data)
                return
            if rest[:1] == ["releases"]:
                if self.command == "POST" and len(rest) == 1:
                    b = json.loads(body)
                    if b["tag_name"] in fake.releases:
                        return self.reply(409, {"message": "Release already exists"})
                    fake.tags.setdefault(b["tag_name"], b["ref"])
                    fake.releases[b["tag_name"]] = {"description": b["description"],
                                                    "links": b.get("assets", {}).get("links", [])}
                    return self.reply(201, {})
                rel = fake.releases.get(rest[1])
                if rel is None:
                    return self.reply(404, {"message": "404 Not Found"})
                if self.command == "POST":
                    rel["links"].append(json.loads(body))
                    return self.reply(201, {})
                return self.reply(200, {"tag_name": rest[1], "assets": {"links": rel["links"]}})
            return self.reply(404, {"message": "no route"})

        do_GET = do_PUT = do_POST = do_HEAD = route

    return H


class GitlabReleaseTests(unittest.TestCase):
    def setUp(self):
        self.fake = Fake()
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.fake))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        env = {"CI_API_V4_URL": f"http://127.0.0.1:{self.server.server_port}/api/v4", "CI_PROJECT_ID": "7",
               "CI_JOB_TOKEN": "jt", "CI_COMMIT_SHA": "c3", "CI_PROJECT_URL": "https://gl/g/p",
               "CI_COMMIT_TITLE": "Direct push"}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)

    def run_cli(self, *argv):
        with mock.patch("sys.stdout") as out:
            code = gr.main(list(argv))
        return code, "".join(c.args[0] for c in out.write.call_args_list).strip()

    def test_first_version_then_patch_then_labels(self):
        self.assertEqual(self.run_cli("version"), (0, "v0.1.0"))
        self.fake.tags.update({"v0.1.9": "c1", "v0.1.10": "c2", "v0.2.0-rc1": "x", "pt-v9.0.0": "y"})
        self.assertEqual(self.run_cli("version"), (0, "v0.1.11"))
        self.fake.mrs["c3"] = [{"state": "merged", "labels": ["Minor"], "title": "T", "iid": 4}]
        self.assertEqual(self.run_cli("version"), (0, "v0.2.0"))
        self.fake.mrs["c3"][0]["labels"] = ["major"]
        self.assertEqual(self.run_cli("version"), (0, "v1.0.0"))
        self.fake.mrs["c3"][0]["state"] = "opened"  # only merged ones count
        self.assertEqual(self.run_cli("version"), (0, "v0.1.11"))
        self.assertEqual(self.run_cli("version", "--prefix", "pt-v"), (0, "pt-v9.0.1"))
        self.assertTrue(all(token == "jt" for _, _, token in self.fake.calls))

    def test_a_rerun_keeps_the_commits_version(self):
        self.fake.tags.update({"v0.1.0": "c3", "v0.1.1": "c4"})
        self.assertEqual(self.run_cli("version"), (0, "v0.1.0"))
        self.assertEqual(self.run_cli("--sha", "c9", "version", "--existing-only"), (0, ""))

    def test_many_tags_are_read_page_by_page(self):
        self.fake.tags.update({f"v0.1.{i}": f"s{i}" for i in range(250)})
        self.assertEqual(self.run_cli("version"), (0, "v0.1.250"))

    def test_tag_creates_the_release_once(self):
        self.fake.tags["v0.1.0"] = "c1"
        self.fake.mrs["c3"] = [{"state": "merged", "labels": [], "title": "Add jumping", "iid": 12,
                               "reference": "!12"}]
        self.assertEqual(self.run_cli("tag"), (0, "v0.1.1"))
        self.assertEqual(self.fake.tags["v0.1.1"], "c3")
        desc = self.fake.releases["v0.1.1"]["description"]
        self.assertIn("- Add jumping (!12)", desc)
        self.assertIn("https://gl/g/p/-/compare/v0.1.0...v0.1.1", desc)
        self.assertEqual(self.run_cli("tag"), (0, "v0.1.1"))  # a re-run
        self.assertEqual(len(self.fake.releases), 1)

    def test_publish_creates_the_release_with_its_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            zip_, pack = Path(tmp, "Game-v0.1.0.zip"), Path(tmp, "ab-maps.pck")
            zip_.write_bytes(b"zip")
            pack.write_bytes(b"pack")
            self.assertEqual(self.run_cli("publish", "--tag", "v0.1.0", "--link", zip_.name, str(zip_), str(pack))[0], 0)
            rel = self.fake.releases["v0.1.0"]
            self.assertEqual([link["name"] for link in rel["links"]], ["Game-v0.1.0.zip"])
            self.assertTrue(rel["links"][0]["url"].endswith("/projects/7/packages/generic/builds/v0.1.0/Game-v0.1.0.zip"))
            self.assertIn("- Direct push", rel["description"])
            self.assertEqual(self.fake.files[("v0.1.0", "ab-maps.pck")], b"pack")
            # Again (the other platform, or a re-run): links are added once, known files skipped.
            other = Path(tmp, "manifest.json")
            other.write_bytes(b"{}")
            puts = sum(1 for c in self.fake.calls if c[0] == "PUT")
            self.run_cli("publish", "--tag", "v0.1.0", "--skip-existing", str(zip_), str(other))
            self.assertEqual([link["name"] for link in rel["links"]], ["Game-v0.1.0.zip", "manifest.json"])
            self.assertEqual(sum(1 for c in self.fake.calls if c[0] == "PUT"), puts + 1)

    def test_upload_only_leaves_the_release_alone(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp, "ab-maps.pck")
            pack.write_bytes(b"pack")
            self.assertEqual(self.run_cli("publish", "--tag", "v0.1.0", "--upload-only", str(pack))[0], 0)
            self.assertEqual(self.fake.releases, {})
            self.assertEqual(self.fake.files[("v0.1.0", "ab-maps.pck")], b"pack")

    def test_download(self):
        self.fake.files[("v0.1.0", "manifest-windows.json")] = b'{"files": []}'
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(self.run_cli("download", "--tag", "v0.1.0", "--out", tmp, "manifest-windows.json")[0], 0)
            self.assertEqual(Path(tmp, "manifest-windows.json").read_bytes(), b'{"files": []}')
            self.assertEqual(self.run_cli("download", "--tag", "v0.0.9", "--out", tmp, "manifest-windows.json")[0], 1)

    def test_tags_newest_first(self):
        self.fake.tags.update({"pt-v0.1.9": "a", "pt-v0.1.10": "b", "v3.0.0": "c"})
        self.assertEqual(self.run_cli("tags", "--prefix", "pt-v"), (0, "pt-v0.1.10\npt-v0.1.9"))

    def test_another_project(self):
        self.run_cli("--project", "yellow-makes-games/bastion", "version")
        self.assertIn("/api/v4/projects/yellow-makes-games%2Fbastion/repository/tags", self.fake.calls[0][1])


if __name__ == "__main__":
    unittest.main()
