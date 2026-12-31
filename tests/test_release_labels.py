# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""The release job's labels module, run as written against a stand-in forge (decision record 0040).

The checked-out tools/release_labels.py module is run with `python3 -I`.
Coverage measures files under tools/ only (ADR-0096); only planted source is
written to a temporary file.
A small HTTP server stands in for the forge's REST API: the config file, tags,
releases and label writes, each write recorded; and for its GraphQL API, which
answers the closed and open pull requests with the fields the checks read.
"""

from __future__ import annotations

import base64
import copy
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
from collections.abc import Iterator
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import cast
from urllib.parse import unquote, urlsplit

import pytest
import yaml
from conftest import ROOT, assert_action_pin, uses_lines

sys.path.insert(0, str(ROOT / "tools"))
import ciwf
from release_candidate import READ_MARGIN
from release_workflows import jobs_sections

TRAIN = ROOT / ".github/workflows/merge-train-release.yml"
COMMIT_A = "a" * 40
COMMIT_B = "b" * 40
TAG_OBJECT = "c" * 40
PENDING = "autorelease: pending"
TAGGED = "autorelease: tagged"
ONE = json.dumps([{"number": 10, "sha": COMMIT_A, "tag": "v1.0.0"}], separators=(",", ":"))
MOVED = [("post_label", 10, [TAGGED]), ("delete_label", 10, PENDING)]
HOLD = "hold,do-not-merge,planted"


def module(name: str = "release_labels") -> str:
    """The release labels module checked out from the workflow's own commit."""
    return (ROOT / "tools" / f"{name}.py").read_text(encoding="utf-8")


def check_release_checkout(path: Path) -> None:
    """The release job runs only its own commit's narrowly checked-out module."""
    job = ciwf.load(path)["jobs"]["release"]
    assert job["permissions"] == {}
    steps = job["steps"]
    checkouts = [
        (index, step)
        for index, step in enumerate(steps)
        if str(step.get("uses", "")).startswith("actions/checkout@")
    ]
    assert len(checkouts) == 1, "one release module checkout"
    checkout_index, checkout = checkouts[0]
    assert checkout["with"] == {
        "repository": "${{ job.workflow_repository }}",
        "ref": "${{ job.workflow_sha }}",
        "path": "merge-train-source",
        "persist-credentials": False,
        "sparse-checkout": (
            "tools/release_candidate.py\ntools/release_labels.py\ntools/release_workflows.py\n"
        ),
        "sparse-checkout-cone-mode": False,
    }
    settings_step = next(step for step in steps if step.get("id") == "settings")
    assert settings_step["env"]["APP_SLUG"] == "${{ steps.token.outputs.app-slug }}"
    positions = {}
    release_index = next(index for index, step in enumerate(steps) if step.get("id") == "release")
    for command in ("settings", "after"):
        runs = [
            (index, step["run"])
            for index, step in enumerate(steps)
            if str(step.get("run", "")).endswith(f'release_labels.py" {command}')
        ]
        assert len(runs) == 1, f"one release module run for {command}"
        run_index, run = runs[0]
        positions[command] = run_index
        assert run == (
            f'python3 "$GITHUB_WORKSPACE/merge-train-source/tools/release_labels.py" {command}'
        )

    assert checkout_index < positions["settings"] < release_index < positions["after"], (
        "checkout < settings < release < after"
    )
    assert_action_pin(
        str(checkout["uses"]), "actions/checkout", uses_lines(path, "release")[checkout_index]
    )


def test_release_module_checkout():
    check_release_checkout(TRAIN)


def test_read_margin_covers_release_job_timeout():
    """The release job can spend its entire time limit between reading and pushing."""
    minutes = ciwf.load(TRAIN)["jobs"]["release"]["timeout-minutes"]
    assert timedelta(minutes=minutes) <= READ_MARGIN


@pytest.mark.parametrize(
    ("old", "new"),
    [
        pytest.param("            tools/release_labels.py", "            tools/missing.py", id="a"),
        pytest.param("ref: ${{ job.workflow_sha }}", "ref: main", id="b"),
        pytest.param(
            "$GITHUB_WORKSPACE/merge-train-source/tools/release_labels.py",
            "$RUNNER_TEMP/release_labels.py",
            id="c",
        ),
    ],
)
def test_planted_release_module_checkout_is_refused(tmp_path, old, new):
    before, separator, release = TRAIN.read_text(encoding="utf-8").partition("\n  release:\n")
    assert separator and old in release
    path = tmp_path / TRAIN.name
    path.write_text(before + separator + release.replace(old, new, 1), encoding="utf-8")
    with pytest.raises(AssertionError):
        check_release_checkout(path)


def test_planted_release_after_before_release_is_refused(tmp_path):
    workflow = ciwf.load(TRAIN)
    steps = workflow["jobs"]["release"]["steps"]
    after_index = next(
        index
        for index, step in enumerate(steps)
        if str(step.get("run", "")).endswith('release_labels.py" after')
    )
    after_step = steps.pop(after_index)
    release_index = next(index for index, step in enumerate(steps) if step.get("id") == "release")
    steps.insert(release_index, after_step)
    path = tmp_path / TRAIN.name
    path.write_text(yaml.safe_dump(workflow), encoding="utf-8")
    with pytest.raises(AssertionError, match="checkout < settings < release < after"):
        check_release_checkout(path)


def release_pull(number: int = 10, labels: tuple = (PENDING,), **fields) -> dict:
    """One merged release pull request as the pulls API answers it."""
    pull = {
        "number": number,
        "merged_at": "2026-10-18T00:00:00Z",
        "merge_commit_sha": COMMIT_A,
        "base": {"ref": "main"},
        "head": {"ref": "release-please--branches--main"},
        "title": "chore(main): release 1.0.0",
        "labels": [{"name": name} for name in labels],
    }
    pull.update(fields)
    return pull


class Forge:
    """What the stand-in forge serves, and every write it saw."""

    def __init__(self) -> None:
        self.config: dict | None = None
        self.workflows: dict[str, str] | None = None
        self.default_branch: object = "main"
        self.repo_error = False
        self.files: dict[str, object] = {}
        self.repo_reads = 0
        self.pulls: list[dict] = []
        self.tags: dict[str, tuple[str, str]] = {}
        self.tag_objects: dict[str, tuple[str, str]] = {}
        self.releases: set[str] = set()
        self.writes: list[tuple] = []
        self.release_writes: list[str] = []
        self.cut: list[int] = []
        self.short: list[int] = []
        self.url = ""
        self.requests: list[str] = []
        self.redirect: str | None = None
        self.train_run = {
            "path": ".github/workflows/merge-train.yml",
            "event": "schedule",
            "head_branch": "main",
            "repository": {"full_name": "Fleet/App"},
            "status": "in_progress",
            "conclusion": None,
        }
        self.dispatch_status = 204
        self.dispatch_detail = "Workflow does not have workflow_dispatch trigger"
        self.dispatches: list[tuple[str, dict]] = []

    def contents(self, _rest: str) -> tuple[int, object]:
        if self.config is None:
            return 404, {"message": "Not Found"}
        content = base64.b64encode(json.dumps(self.config).encode()).decode()
        return 200, {"type": "file", "encoding": "base64", "content": content}

    def workflow_contents(self, rest: str) -> tuple[int, object]:
        if self.workflows is None:
            return 404, {"message": "Not Found"}
        rest = rest.lstrip("/")
        if not rest:
            entries = [
                {
                    "name": name,
                    "path": f".github/workflows/{name}",
                    "type": "file",
                    "url": f"{self.url}/repos/fleet/app/contents/.github/workflows/{name}",
                }
                for name in sorted(self.workflows)
            ]
            return 200, entries
        if rest not in self.workflows:
            return 404, {"message": "Not Found"}
        content = base64.b64encode(self.workflows[rest].encode("utf-8")).decode("utf-8")
        return 200, {"type": "file", "encoding": "base64", "content": content}

    def release_file(self, path: str) -> tuple[int, object]:
        """A file of the release commit; the request must name that commit."""
        if path not in self.files or not self.requests[-1].endswith(f"?ref={COMMIT_B}"):
            return 404, {"message": "Not Found"}
        text = self.files[path]
        if not isinstance(text, str):
            return 200, text
        return 200, {"content": base64.encodebytes(text.encode()).decode()}

    def pull(self, rest: str) -> tuple[int, object]:
        found = [p for p in self.pulls if str(p["number"]) == rest]
        return (200, found[0]) if found else (404, {"message": "Not Found"})

    def matching_refs(self, tag: str) -> tuple[int, object]:
        if tag not in self.tags:
            return 200, []
        sha, kind = self.tags[tag]
        return 200, [{"ref": f"refs/tags/{tag}", "object": {"sha": sha, "type": kind}}]

    def tag_object(self, sha: str) -> tuple[int, object]:
        if sha not in self.tag_objects:
            return 404, {"message": "Not Found"}
        target, kind = self.tag_objects[sha]
        return 200, {"sha": sha, "object": {"sha": target, "type": kind}}

    def release(self, tag: str) -> tuple[int, object]:
        return (200, {"tag_name": tag}) if tag in self.releases else (404, {"message": "Not Found"})

    def candidate_proof(self, query: str) -> dict:
        """Return only the updated pull fields selected by the candidate query."""
        proof = copy.deepcopy(getattr(self, "proof", {}))
        selection = re.search(
            r"updated: pullRequests\([^)]*\) { nodes { ((?:[^{}]|{[^{}]*})*) } }",
            " ".join(query.split()),
        )
        if not selection:
            proof.pop("updated", None)
            return proof
        candidate = re.search(r"candidate: .*? nodes { ([^{}]*)", " ".join(query.split()))
        for node in (proof.get("candidate") or {}).get("nodes") or []:
            if node and "body" not in candidate.group(1).split():
                node.pop("body", None)
        fields = set(re.findall(r"\w+(?: { [^{}]+ })?", selection.group(1)))
        if "mergeCommit { oid }" in fields:
            fields.add("mergeCommit")
        for node in ((proof.get("updated") or {}).get("nodes") or [])[:100]:
            for key in node.keys() - fields:
                del node[key]
        return proof

    def graphql(self, request: dict) -> tuple[int, object]:
        """The pull request read: the closed and open lists, in the shape GraphQL answers."""
        assert request["variables"] == {"owner": "fleet", "name": "app"}, request["variables"]
        if self.config is None:
            return 200, {"data": {"repository": None}, "errors": [{"type": "NOT_FOUND"}]}

        def node(pull: dict) -> dict:
            sha = pull.get("merge_commit_sha")
            return {
                "number": pull["number"],
                "state": "OPEN" if pull.get("state") == "open" else "MERGED",
                "title": pull.get("title"),
                "mergedAt": pull.get("merged_at"),
                "mergeCommit": {"oid": sha} if sha else None,
                "baseRefName": (pull.get("base") or {}).get("ref"),
                "headRefName": (pull.get("head") or {}).get("ref"),
                "labels": {"nodes": pull.get("labels", [])},
            }

        opened = [node(p) for p in self.pulls if p.get("state") == "open"]
        # The closed read as the query asks for it: its label filter and its count, newest first.
        args = re.search(r"closed: pullRequests\(([^)]*)\)", request["query"]).group(1)
        first = int(re.search(r"first: (\d+)", args).group(1))
        closed_pulls = [p for p in self.pulls if p.get("state") != "open"]
        if f'labels: ["{PENDING}"]' in args:
            closed_pulls = [
                p for p in closed_pulls if PENDING in {lbl["name"] for lbl in p.get("labels", [])}
            ]
        closed = [node(p) for p in closed_pulls[:first]]
        repo = {"closed": {"nodes": closed}, "open": {"nodes": opened}}
        if "candidate: pullRequests" in request["query"]:
            repo.update(self.candidate_proof(request["query"]))
        body = json.dumps({"data": {"repository": repo}}).encode()
        return 200, body[: self.cut.pop(0)] if self.cut else body

    def get(self, path: str) -> tuple[int, object]:
        """The answer to one GET, by the part of the path after fleet/app."""
        if path == "/repos/fleet/app":
            self.repo_reads += 1
            if self.repo_error:
                return 500, {"message": "repository read failed"}
            return 200, {"default_branch": self.default_branch} if hasattr(
                self, "default_branch"
            ) else {}
        rest = path.removeprefix("/repos/fleet/app/")
        if rest == "actions/runs/123":
            return 200, self.train_run
        routes = (
            ("contents/release-please-config.json", self.contents),
            ("contents/.github/workflows", self.workflow_contents),
            ("contents/", self.release_file),
            ("pulls/", self.pull),
            ("git/matching-refs/tags/", self.matching_refs),
            ("git/tags/", self.tag_object),
            ("releases/tags/", self.release),
        )
        for prefix, answer in routes:
            if rest.startswith(prefix):
                return answer(unquote(rest.removeprefix(prefix)))
        return 404, {"message": "Not Found"}


class Handler(BaseHTTPRequestHandler):
    """Serves the forge on the server and records its writes."""

    def log_message(self, *args: object) -> None:
        del args

    def answer(self, code: int, body: object, short: int | None = None) -> None:
        """The body whole, or cut at `short` bytes under the whole length, as the forge cuts it."""
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data if short is None else data[:short])

    @property
    def forge(self) -> Forge:
        return cast(ForgeServer, self.server).forge

    def do_GET(self) -> None:
        self.forge.requests.append(self.path)
        if self.forge.redirect is not None:
            target, self.forge.redirect = self.forge.redirect, None
            self.send_response(302)
            self.send_header("Location", target)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self.answer(*self.forge.get(urlsplit(self.path).path))

    def do_POST(self) -> None:
        forge: Forge = self.forge
        path = urlsplit(self.path).path
        length = int(self.headers.get("Content-Length", 0))
        if "/actions/workflows/" in path:
            forge.dispatches.append((path, json.loads(self.rfile.read(length))))
            body = b"" if forge.dispatch_status == 204 else {"message": forge.dispatch_detail}
            self.answer(forge.dispatch_status, body)
            return
        if path == "/graphql":
            code, body = forge.graphql(json.loads(self.rfile.read(length)))
            self.answer(code, body, forge.short.pop(0) if forge.short else None)
            return
        if "/releases" in path:
            forge.release_writes.append(path)
            self.answer(405, {"message": "no release is written in these tests"})
            return
        labels = json.loads(self.rfile.read(length) or b"{}").get("labels", [])
        number = int(path.split("/issues/")[1].removesuffix("/labels"))
        forge.writes.append(("post_label", number, labels))
        self.answer(200, [{"name": name} for name in labels])

    def do_DELETE(self) -> None:
        forge: Forge = self.forge
        head, _, label = urlsplit(self.path).path.partition("/labels/")
        forge.writes.append(("delete_label", int(head.split("/issues/")[1]), unquote(label)))
        self.answer(200, [])


class ForgeServer(ThreadingHTTPServer):
    forge: Forge


@pytest.fixture
def forge() -> Iterator[Forge]:
    """A stand-in forge on a free local port."""
    stand_in = Forge()
    server = ForgeServer(("127.0.0.1", 0), Handler)
    server.forge = stand_in
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stand_in.url = f"http://127.0.0.1:{server.server_port}"
    yield stand_in
    server.shutdown()
    server.server_close()


def run(
    tmp_path: Path,
    command: str,
    env: dict,
    source: str | None = None,
    workflow_source: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the checked-out module, or a temporary file containing planted source."""
    path = ROOT / "tools/release_labels.py"
    planted = {
        "release_candidate": None,
        "release_labels": source,
        "release_workflows": workflow_source,
    }
    if any(text is not None and text != module(name) for name, text in planted.items()):
        for name, text in planted.items():
            target = tmp_path / f"{name}.py"
            shutil.copyfile(ROOT / "tools" / target.name, target)
            if text is not None:
                target.write_text(text, encoding="utf-8")
        path = tmp_path / "release_labels.py"
    # A runner sets GITHUB_GRAPHQL_URL to the real forge; only the stand-in may answer.
    host = {key: value for key, value in os.environ.items() if key != "GITHUB_GRAPHQL_URL"}
    return subprocess.run(
        [sys.executable, "-I", str(path), command],
        cwd=tmp_path,
        env={**host, "TOKEN": "planted", "REPO": "fleet/app", **env},
        capture_output=True,
        text=True,
        check=False,
        timeout=60,
    )


def settings(
    tmp_path: Path,
    forge: Forge,
    source: str | None = None,
    workflow_source: str | None = None,
) -> tuple[subprocess.CompletedProcess[str], str]:
    """The settings command and the outputs it wrote."""
    out = tmp_path / "output"
    out.write_text("", encoding="utf-8")
    env = {
        "GITHUB_API_URL": forge.url,
        "GITHUB_GRAPHQL_URL": f"{forge.url}/graphql",
        "GITHUB_OUTPUT": str(out),
        "HOLD_LABELS": HOLD,
        "APP_SLUG": "train",
    }
    done = run(tmp_path, "settings", env, source, workflow_source)
    return done, out.read_text(encoding="utf-8")


def after(
    tmp_path: Path,
    forge: Forge,
    skip: str,
    outcome: str,
    pending: str = ONE,
    source: str | None = None,
    workflow_source: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """The command of the step after the release step."""
    env = {"GITHUB_API_URL": forge.url, "SKIP": skip, "OUTCOME": outcome, "PENDING": pending}
    return run(tmp_path, "after", env, source, workflow_source)


def test_module_passes_ruff():
    paths = [
        ROOT / "tools" / f"{name}.py"
        for name in ("release_candidate", "release_labels", "release_workflows")
    ]
    ruff = ROOT / ".venv/bin/ruff"
    command = [str(ruff)] if ruff.exists() else [sys.executable, "-m", "ruff"]
    for args in (["check"], ["format", "--check"]):
        done = subprocess.run(
            [*command, *args, *map(str, paths)],
            capture_output=True,
            text=True,
            check=False,
            timeout=60,
        )
        assert done.returncode == 0, done.stdout + done.stderr


def test_release_modules_complexity_bounds():
    """All release modules obey McCabe 10, including the extracted parser."""
    from conftest import Tree
    from test_lint import ruff

    paths = [
        ROOT / "tools" / f"{name}.py"
        for name in ("release_candidate", "release_labels", "release_workflows")
    ]
    done = ruff(
        Tree(ROOT / "tools"),
        "check",
        "--select",
        "C901",
        "--config",
        "lint.mccabe.max-complexity=10",
        *map(str, paths),
    )
    assert done.returncode == 0, done.stdout + done.stderr


def test_settings_refuses_file_url_before_read(tmp_path, forge):
    canary_root = tmp_path / "canary"
    canary = canary_root / "repos/fleet/app/contents/release-please-config.json"
    canary.parent.mkdir(parents=True)
    content = "PLANTED_FILE_CANARY_MUST_NOT_APPEAR"
    canary.write_text(content, encoding="utf-8")
    output = tmp_path / "output"
    output.write_text("", encoding="utf-8")
    done = run(
        tmp_path,
        "settings",
        {
            "GITHUB_API_URL": canary_root.as_uri(),
            "GITHUB_GRAPHQL_URL": f"{forge.url}/graphql",
            "GITHUB_OUTPUT": str(output),
        },
    )
    assert done.returncode != 0
    assert "call URL refused: HTTPS or loopback HTTP required" in done.stderr
    assert content not in done.stdout + done.stderr + output.read_text(encoding="utf-8")
    assert forge.requests == []


def test_settings_refuses_ftp_url_before_connection(tmp_path, forge):
    forge.url = "ftp://127.0.0.1:1/"
    done, outputs = settings(tmp_path, forge)
    assert done.returncode != 0
    assert "call URL refused: HTTPS or loopback HTTP required" in done.stderr
    assert outputs == ""
    assert forge.requests == []


@pytest.mark.parametrize(
    ("url", "allowed"),
    [
        ("https://api.github.com/x", True),
        ("http://127.0.0.1:5/x", True),
        ("http://localhost/x", True),
        ("http://[::1]/x", True),
        ("http://api.github.com/x", False),
        ("file:///etc/hostname", False),
        ("ftp://127.0.0.1/x", False),
        ("data:,x", False),
        ("HTTPS://", False),
        ("HTTPS://api.github.com/x", False),
        ("http://[invalid/x", False),
    ],
)
def test_release_url_allow_list(url, allowed):
    """Judge URLs in process without opening a connection or reading the named paths."""
    spec = importlib.util.spec_from_file_location(
        "release_labels", ROOT / "tools/release_labels.py"
    )
    assert spec is not None and spec.loader is not None
    labels = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(labels)
    assert labels.allowed_url(url) is allowed


@pytest.mark.parametrize(
    "target",
    ["ftp://127.0.0.1:1/x", "data:,x", "file:///unused-canary", "HTTP://127.0.0.1:1/x"],
)
def test_settings_refuses_redirect_url(tmp_path, forge, target):
    forge.redirect = target
    done, outputs = settings(tmp_path, forge)
    assert done.returncode != 0
    assert "redirect URL refused: HTTPS or loopback HTTP required" in done.stderr
    assert outputs == ""
    assert forge.requests == ["/repos/fleet/app/contents/release-please-config.json"]


@pytest.mark.parametrize("absolute", [False, True], ids=["relative", "absolute"])
def test_settings_follows_allowed_redirect(tmp_path, forge, absolute):
    forge.config = {}
    path = "/repos/fleet/app/contents/release-please-config.json"
    forge.redirect = f"{forge.url}{path}" if absolute else "release-please-config.json"
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=false\npending=[]\nfrozen=false\n"
    assert forge.requests[:2] == [path, path]


def test_skipped_release_moves_the_label_and_writes_no_release(tmp_path, forge):
    """The planted repository writes its own release: no release, label moved, tagged first."""
    forge.config = {"skip-github-release": True}
    forge.pulls = [release_pull()]
    forge.tags = {"v1.0.0": (COMMIT_A, "commit")}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == f"skip=true\npending={ONE}\nfrozen=false\n"
    done = after(tmp_path, forge, "true", "skipped")
    assert done.returncode == 0, done.stdout + done.stderr
    assert (forge.writes, forge.release_writes) == (MOVED, [])


def test_without_the_move_the_label_stays(tmp_path, forge):
    mutant = module().replace(
        'call(post_url, token, method="POST", body={"labels": [TAGGED_LABEL]})', "pass"
    )
    mutant = mutant.replace('call(del_url, token, method="DELETE")', "pass")
    assert mutant != module()
    forge.tags = {"v1.0.0": (COMMIT_A, "commit")}
    done = after(tmp_path, forge, "true", "skipped", source=mutant)
    assert done.returncode == 0, done.stdout + done.stderr
    assert forge.writes == []


@pytest.mark.parametrize("mutated", [False, True])
def test_label_waits_for_the_tag_on_the_merge_commit(tmp_path, forge, mutated):
    """A tag on another commit leaves the label; the mutant without the check moves it."""
    source = module()
    if mutated:
        source = source.replace('if commit == item["sha"]:', "if True:")
        assert source != module()
    forge.tags = {"v1.0.0": (COMMIT_B, "commit")}
    done = after(tmp_path, forge, "true", "skipped", source=source)
    assert done.returncode == (0 if mutated else 1), done.stdout + done.stderr
    assert forge.writes == (MOVED if mutated else [])
    assert ("keeps autorelease: pending" in done.stdout) is not mutated


KEPT_TEXT = "release-please aborts until the label moves"


@pytest.mark.parametrize(
    ("tags", "where"),
    [
        ({}, "is missing"),
        ({"v1.0.0": (COMMIT_B, "commit")}, f"is on {COMMIT_B}"),
        ({"v1.0.0": (TAG_OBJECT, "tag")}, f"is on tree {COMMIT_A}"),
        ({"v1.0.0": (COMMIT_A, "blob")}, f"is on blob {COMMIT_A}"),
    ],
    ids=["tag-missing", "tag-off-merge-commit", "annotated-tag-on-a-tree", "tag-on-a-blob"],
)
def test_planted_kept_pending_label_fails_the_job_by_name(tmp_path, forge, tags, where):
    """The plugin-lastfm case: the label stays, so release-please would abort; the job says so.

    A tag that exists but names no commit is reported with the type and sha it names.
    """
    forge.tags = tags
    forge.tag_objects = {TAG_OBJECT: (COMMIT_A, "tree")}
    done = after(tmp_path, forge, "true", "skipped")
    assert done.returncode == 1, done.stdout + done.stderr
    assert forge.writes == []
    expected = (
        f"::error::pull #10 keeps {PENDING}: tag v1.0.0 {where}, "
        f"not on merge commit {COMMIT_A}; {KEPT_TEXT}"
    )
    assert expected in done.stdout, done.stdout


def test_planted_pending_pull_older_than_twenty_closed_is_read(tmp_path, forge):
    """A pending release pull request behind 25 newer merged ones is still found and listed."""
    forge.config = {}
    newer = [release_pull(100 + n, labels=(TAGGED,)) for n in range(25)]
    forge.pulls = [*newer, release_pull()]
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == f"skip=false\npending={ONE}\nfrozen=false\n", outputs


@pytest.mark.parametrize(("kind", "moved"), [("commit", MOVED), ("tree", [])])
def test_annotated_tag_is_followed_to_a_commit_only(tmp_path, forge, kind, moved):
    forge.tags = {"v1.0.0": (TAG_OBJECT, "tag")}
    forge.tag_objects = {TAG_OBJECT: (COMMIT_A, kind)}
    done = after(tmp_path, forge, "true", "skipped")
    assert done.returncode == (0 if moved else 1), done.stdout + done.stderr
    assert forge.writes == moved


def existing_release(forge: Forge) -> None:
    """release-please moved the label, the release exists, its tag names the merge commit."""
    forge.pulls = [release_pull(labels=(TAGGED,))]
    forge.tags = {"v1.0.0": (COMMIT_A, "commit")}
    forge.releases = {"v1.0.0"}


def test_existing_release_on_the_release_commit_is_done(tmp_path, forge):
    existing_release(forge)
    done = after(tmp_path, forge, "false", "failure")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "::notice::release v1.0.0 existed on the release commit; done" in done.stdout
    assert forge.writes == []


def tag_elsewhere(forge: Forge) -> None:
    forge.tags = {"v1.0.0": (COMMIT_B, "commit")}


def still_pending(forge: Forge) -> None:
    forge.pulls = [release_pull()]


def no_release(forge: Forge) -> None:
    forge.releases = set()


CHECKS = [
    (tag_elsewhere, ONE, 'if commit != item["sha"]:', f"commit {COMMIT_B} != {COMMIT_A}"),
    (still_pending, ONE, "if PENDING_LABEL in labels:", f"still carries {PENDING}"),
    (no_release, ONE, "if status != 200:", "release v1.0.0 returned HTTP 404"),
    (lambda forge: None, "[]", "if not pending:", "release step failed and pending is empty"),
]


@pytest.mark.parametrize(("plant", "pending", "check", "error"), CHECKS)
def test_any_other_failed_release_stays_red(tmp_path, forge, plant, pending, check, error):
    existing_release(forge)
    plant(forge)
    done = after(tmp_path, forge, "false", "failure", pending)
    assert done.returncode == 1, done.stdout + done.stderr
    assert error in done.stdout


@pytest.mark.parametrize(("plant", "pending", "check", "error"), CHECKS)
def test_without_each_check_the_failure_turns_green(tmp_path, forge, plant, pending, check, error):
    del error
    mutant = module().replace(check, "if False:")
    assert mutant != module()
    existing_release(forge)
    plant(forge)
    done = after(tmp_path, forge, "false", "failure", pending, source=mutant)
    assert done.returncode == 0, done.stdout + done.stderr


@pytest.mark.parametrize("outcome", ["success", "skipped"])
def test_release_step_that_did_not_fail_needs_no_judge(tmp_path, forge, outcome):
    done = after(tmp_path, forge, "false", outcome)
    assert done.returncode == 0, done.stdout + done.stderr
    assert forge.writes == []


@pytest.mark.parametrize("outcome", ["cancelled", ""])
def test_unexpected_outcome_is_red(tmp_path, forge, outcome):
    done = after(tmp_path, forge, "false", outcome)
    assert done.returncode == 1
    assert "unexpected release outcome" in done.stdout


@pytest.mark.parametrize(
    ("config", "skip"),
    [
        ({}, "false"),
        ({"skip-github-release": True, "packages": {".": {}}}, "true"),
        (
            {"packages": {"a": {"skip-github-release": True}, "b": {"skip-github-release": True}}},
            "true",
        ),
        ({"skip-github-release": True, "packages": {".": {"skip-github-release": False}}}, "false"),
    ],
)
def test_skip_is_the_effective_value_of_every_package(tmp_path, forge, config, skip):
    forge.config = config
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == f"skip={skip}\npending=[]\nfrozen=false\n"


def test_mixed_skip_is_an_error(tmp_path, forge):
    forge.config = {"packages": {"a": {"skip-github-release": True}, "b": {}}}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 1
    assert "::error::mixed skip-github-release across packages: a=True, b=False" in done.stdout
    assert outputs == ""


def test_tag_without_v_when_the_config_says_so(tmp_path, forge):
    forge.config = {"include-v-in-tag": False}
    forge.pulls = [release_pull(title="chore(main): release 0.2.0")]
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert '"tag":"0.2.0"' in outputs


@pytest.mark.parametrize(
    "fields",
    [
        {"merged_at": None},
        {"head": {"ref": "feat/release"}},
        {"title": "chore(main): release 1.0"},
        {"merge_commit_sha": "a" * 39},
    ],
)
def test_pending_pull_failing_a_release_check_is_named_not_listed(tmp_path, forge, fields):
    forge.config = {}
    forge.pulls = [release_pull(**fields), release_pull(11, labels=(TAGGED,))]
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "::warning::pull #10 labelled autorelease: pending fails release checks" in done.stdout
    assert outputs == "skip=false\npending=[]\nfrozen=false\n"


def test_refused_read_is_an_error_line(tmp_path, forge):
    done, _ = settings(tmp_path, forge)
    assert done.returncode == 1
    assert done.stdout.startswith("::error title=Release labels::settings:")
    assert "Traceback" not in done.stderr


SANDBOX_HEAD = "release-please--branches--main--components--sandbox"
SANDBOX_CONFIG = {
    "include-component-in-tag": False,
    "packages": {".": {"package-name": "sandbox"}},
}


def component_release(forge: Forge) -> None:
    """jellysin/release-helper-sandbox pull 87: a component branch, no component in the tag."""
    forge.config = SANDBOX_CONFIG
    forge.pulls = [release_pull(head={"ref": SANDBOX_HEAD})]


def test_component_branch_is_a_release_pull(tmp_path, forge):
    component_release(forge)
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == f"skip=false\npending={ONE}\nfrozen=false\n"


def test_component_branch_release_that_existed_is_done(tmp_path, forge):
    """The k8s main run of 7e34991b: release-please moved the label, the release existed."""
    component_release(forge)
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    pending = outputs.split("pending=", 1)[1].split("\n", 1)[0]
    existing_release(forge)
    forge.pulls = [release_pull(labels=(TAGGED,), head={"ref": SANDBOX_HEAD})]
    done = after(tmp_path, forge, "false", "failure", pending)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "release v1.0.0 existed on the release commit; done" in done.stdout


def test_without_the_component_branch_the_release_stays_red(tmp_path, forge):
    """The mutant that reads only the bare branch name leaves pending empty, as on k8s."""
    source = module().replace("(?:--components--(.+))?", "")
    assert source != module()
    component_release(forge)
    settings_path = tmp_path / "output"
    settings_path.write_text("", encoding="utf-8")
    env = {
        "GITHUB_API_URL": forge.url,
        "GITHUB_GRAPHQL_URL": f"{forge.url}/graphql",
        "GITHUB_OUTPUT": str(settings_path),
    }
    done = run(tmp_path, "settings", env, source)
    assert "fails release checks" in done.stdout
    pending = settings_path.read_text(encoding="utf-8").split("pending=", 1)[1].split("\n", 1)[0]
    existing_release(forge)
    done = after(tmp_path, forge, "false", "failure", pending, source=source)
    assert done.returncode == 1
    assert "release step failed and pending is empty" in done.stdout


@pytest.mark.parametrize(
    ("config", "head", "title", "tag"),
    [
        ({}, "main--components--app", "chore(main): release app 1.0.0", "app-v1.0.0"),
        (
            {"tag-separator": "/"},
            "main--components--app",
            "chore(main): release 1.0.0",
            "app/v1.0.0",
        ),
        (
            {
                "packages": {
                    "a": {"component": "a"},
                    "b": {"component": "b", "include-v-in-tag": False},
                }
            },
            "main--components--b",
            "chore(main): release b 2.0.0",
            "b-2.0.0",
        ),
        ({}, "main", "chore: release 1.0.0-rc.1", "v1.0.0-rc.1"),
        ({}, "main", "chore(main): release v1.0.0", "v1.0.0"),
    ],
)
def test_tag_follows_release_please(tmp_path, forge, config, head, title, tag):
    forge.config = config
    forge.pulls = [release_pull(head={"ref": f"release-please--branches--{head}"}, title=title)]
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert f'"tag":"{tag}"' in outputs


@pytest.mark.parametrize(
    ("config", "title"),
    [
        ({"pull-request-title-pattern": "release: ${version}"}, "release: 1.0.0"),
        ({}, "chore(other): release 1.0.0"),
        ({}, "chore(main): release main"),
    ],
)
def test_title_release_please_would_not_read_is_named(tmp_path, forge, config, title):
    forge.config = config
    forge.pulls = [release_pull(title=title)]
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "::warning::pull #10 labelled autorelease: pending fails release checks" in done.stdout
    assert outputs == "skip=false\npending=[]\nfrozen=false\n"


def open_release_pull(
    number: int, labels: tuple, head: str = "release-please--branches--main"
) -> dict:
    """One open release pull request as the pulls API answers it."""
    return {
        "number": number,
        "state": "open",
        "merged_at": None,
        "base": {"ref": "main"},
        "head": {"ref": head},
        "title": "chore(main): release 1.0.0",
        "labels": [{"name": name} for name in labels],
    }


@pytest.mark.parametrize(
    ("labels", "frozen"),
    [
        ((PENDING, "autorelease: cut"), "true"),
        ((PENDING, "hold"), "true"),
        ((PENDING, "type:chore", "autorelease: cut", "hold"), "true"),
        ((PENDING,), "false"),
        ((PENDING, "type:chore"), "false"),
    ],
)
def test_frozen_release_pull_request_is_not_updated(tmp_path, forge, labels, frozen):
    """The planted case: an open release pull request a person cut or held stays as it is."""
    forge.config = {}
    forge.pulls = [open_release_pull(11, labels)]
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs.endswith(f"frozen={frozen}\n"), outputs
    assert ("is frozen; not updated" in done.stdout) == (frozen == "true")


def test_label_on_another_head_freezes_nothing(tmp_path, forge):
    forge.config = {}
    forge.pulls = [open_release_pull(11, (PENDING, "hold"), head="feat/change-1")]
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs.endswith("frozen=false\n"), outputs


def test_without_the_frozen_read_the_cut_pull_request_is_updated(tmp_path, forge):
    mutant = module().replace("named = sorted((labels & hold) | release)", "named = []")
    assert mutant != module()
    forge.config = {}
    forge.pulls = [open_release_pull(11, (PENDING, "autorelease: cut", "hold"))]
    done, outputs = settings(tmp_path, forge, mutant)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs.endswith("frozen=false\n"), outputs


def test_truncated_read_is_retried(tmp_path, forge):
    forge.config = {}
    forge.pulls = [release_pull()]
    forge.cut = [100]
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"pending={ONE}" in outputs
    assert forge.cut == []


def test_three_truncated_reads_fail_by_name(tmp_path, forge):
    forge.config = {}
    forge.pulls = [release_pull()]
    forge.cut = [100, 100, 100, 100]
    done, _ = settings(tmp_path, forge)
    assert done.returncode == 1
    assert "invalid JSON response after 3 attempts" in done.stdout
    assert forge.cut == [100]


def test_cut_body_is_retried(tmp_path, forge):
    """The forge's own cut: the whole length announced, the connection closed early."""
    forge.config = {}
    forge.pulls = [release_pull()]
    forge.short = [100]
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"pending={ONE}" in outputs
    assert forge.short == []


def test_three_cut_bodies_fail_by_name(tmp_path, forge):
    """The planted case of cordanaLLM/imago run 40041378238: a cut that repeats is named a cut."""
    forge.config = {}
    forge.pulls = [release_pull()]
    forge.short = [100, 100, 100, 100]
    done, _ = settings(tmp_path, forge)
    assert done.returncode == 1
    assert "/graphql: body cut after 3 attempts: 100 of " in done.stdout, done.stdout
    assert forge.short == [100]


def test_without_the_length_check_the_cut_is_not_named(tmp_path, forge):
    check = "if length and length.isdigit() and len(raw) != int(length):"
    mutant = module().replace(check, "if False:")
    assert mutant != module()
    forge.config = {}
    forge.pulls = [release_pull()]
    forge.short = [100, 100, 100]
    done, _ = settings(tmp_path, forge, mutant)
    assert done.returncode == 1
    assert "body cut" not in done.stdout, done.stdout


def test_large_page_of_full_pulls_reads_whole(tmp_path, forge):
    """Twenty closed and a hundred open pulls, near 900 kB, read to the end."""
    forge.config = {}
    long_title = "chore: " + "x" * 7500
    forge.pulls = [
        release_pull(),
        *(release_pull(20 + n, labels=(TAGGED,), title=long_title) for n in range(19)),
        *(open_release_pull(100 + n, ("type:chore",), head=f"feat/{n}") for n in range(100)),
    ]
    for pull in forge.pulls[20:]:
        pull["title"] = long_title
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == f"skip=false\npending={ONE}\nfrozen=false\n", outputs


PLANTED_WORKFLOW = """name: Release
on:
  push:
    branches: [main]
jobs:
  release:
    runs-on: ubuntu-latest
    steps:
      - uses: googleapis/release-please-action@45996ed1f6d02564a971a2fa1b5860e934307cf7 # v5.0.0
"""
UNRELATED_WORKFLOW = """name: CI
on: [push]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      # mentions googleapis/release-please-action in a comment
      - uses: actions/checkout@v4
"""
HELPER_SHA = "0c04f543518359a7fc56dfca10ed918ac9919d08"
# The jellysin/.github v0.1.0 shape: a job-level call of the shared release-please workflow.
PLANTED_REUSABLE_WORKFLOW = f"""name: Release automation
on:
  push:
    branches: [main]
jobs:
  release-please:
    uses: jellysin/release-helper/.github/workflows/release-please.yml@{HELPER_SHA} # v1.6.2
    secrets: inherit
"""
PLANTED_PUBLISH_WORKFLOW = """name: Release
on:
  release:
    types: [published]
jobs:
  publish:
    runs-on: ubuntu-latest
    steps:
      - uses: jellysin/release-helper/actions/publish@0c04f543518359a7fc56dfca10ed918ac9919d08
"""
UNRELATED_REUSABLE_WORKFLOW = """name: CI
on: [push]
jobs:
  test:
    uses: fleet/ci/.github/workflows/test.yml@0c04f543518359a7fc56dfca10ed918ac9919d08
"""


@pytest.mark.parametrize("mutated", [False, True])
def test_planted_own_release_workflow_skips_release(tmp_path, forge, mutated):
    """A repository running release-please in its own workflow sets skip=true."""
    source = module()
    if mutated:
        source = source.replace(
            "def reads_own_release(api_url, repo, token):",
            "def reads_own_release(api_url, repo, token):\n    return False",
        )
        assert source != module()
    forge.config = {}
    forge.workflows = {"release-please.yml": PLANTED_WORKFLOW}
    done, outputs = settings(tmp_path, forge, source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "false" if mutated else "true"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"
    assert (
        "::notice::fleet/app runs release-please in its own workflow release-please.yml; "
        "the train creates no release\n" in done.stdout
    ) is not mutated


@pytest.mark.parametrize(
    "workflow",
    [
        pytest.param(
            PLANTED_WORKFLOW.replace("jobs:\n", "jobs:\n# release jobs\n"),
            id="after-jobs",
        ),
        pytest.param(
            PLANTED_WORKFLOW.replace(
                "jobs:\n",
                "jobs:\n" + UNRELATED_WORKFLOW.split("jobs:\n", 1)[1] + "# release jobs\n",
            ),
            id="between-jobs",
        ),
        pytest.param(PLANTED_WORKFLOW + "# end of workflow", id="at-eof"),
        pytest.param(
            PLANTED_WORKFLOW.replace("jobs:\n", "# release jobs\njobs:\n"),
            id="before-jobs",
        ),
    ],
)
def test_planted_jobs_comments_skip_release(tmp_path, forge, workflow):
    """Column-zero comments leave the repository's release job visible."""
    forge.config = {}
    forge.workflows = {"release-please.yml": workflow}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=true\npending=[]\nfrozen=false\n"
    assert (
        "::notice::fleet/app runs release-please in its own workflow release-please.yml; "
        "the train creates no release\n" in done.stdout
    )


@pytest.mark.parametrize(
    "suffix",
    [
        pytest.param(key + ":\n" + PLANTED_WORKFLOW.split("jobs:\n", 1)[1], id=key)
        for key in ("env", "permissions", "concurrency")
    ]
    + [pytest.param("# uses: googleapis/release-please-action@v4\n", id="comment-only-action")],
)
def test_jobs_comments_do_not_create_release_jobs(tmp_path, forge, suffix):
    """A real top-level boundary and comment text cannot create a release job."""
    forge.config = {}
    forge.workflows = {"ci.yml": UNRELATED_WORKFLOW + suffix}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=false\npending=[]\nfrozen=false\n"
    assert "runs release-please in its own workflow" not in done.stdout


@pytest.mark.parametrize("key", ["env", "permissions", "concurrency", "jobs"])
def test_jobs_sections_comments_and_boundaries(key):
    """Comments stay inside sections; every real top-level key ends one."""
    lines = ["# release jobs", "  release:", "    runs-on: ubuntu-latest", "# end"]
    content = "# before\njobs:\n" + "\n".join(lines) + f"\n{key}:\n  next: value\n"
    expected = [lines, ["  next: value"]] if key == "jobs" else [lines]
    assert list(jobs_sections(content)) == expected


@pytest.mark.parametrize("mutated", [False, True])
def test_planted_reusable_release_workflow_skips_release(tmp_path, forge, mutated):
    """A repository running reusable release-please workflow sets skip=true."""
    source = module("release_workflows")
    if mutated:
        source = source.replace(
            "any(target.startswith(w) for w in KNOWN_RELEASE_WORKFLOWS)",
            "False",
        )
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = {
        "release-automation.yml": PLANTED_REUSABLE_WORKFLOW,
        "release.yml": PLANTED_PUBLISH_WORKFLOW,
    }
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "false" if mutated else "true"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"
    assert (
        "::notice::fleet/app runs release-please in its own workflow release-automation.yml; "
        "the train creates no release\n" in done.stdout
    ) is not mutated


@pytest.mark.parametrize("mutated", [False, True])
def test_forwarded_config_expression_skips_release(tmp_path, forge, mutated):
    """A reusable call forwarding config_file via expression is not treated as custom."""
    source = module("release_workflows")
    if mutated:
        source = source.replace(
            "if expr_open not in val:",
            "if True:",
        )
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = {
        "release-automation.yml": FORWARDED_CONFIG_REUSABLE_WORKFLOW,
        "release.yml": PLANTED_PUBLISH_WORKFLOW,
    }
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "false" if mutated else "true"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"


@pytest.mark.parametrize("mutated", [False, True])
def test_embedded_expression_is_custom_config(tmp_path, forge, mutated):
    """An expression embedded in a literal path is treated as custom config."""
    source = module("release_workflows")
    if mutated:
        source = source.replace(
            'stripped.startswith(expr_open) and stripped.endswith("}}")',
            "True",
        )
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = {
        "release-automation.yml": EMBEDDED_EXPR_CONFIG_WORKFLOW,
        "release.yml": PLANTED_PUBLISH_WORKFLOW,
    }
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "true" if mutated else "false"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"


@pytest.mark.parametrize("mutated", [False, True])
def test_literal_string_expression_is_custom_config(tmp_path, forge, mutated):
    """A literal string expression resolving to a non-default path is custom."""
    source = module("release_workflows")
    if mutated:
        source = source.replace(
            "return lit.group(1) != default",
            "return False",
        )
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = {
        "release-automation.yml": LITERAL_EXPR_CONFIG_WORKFLOW,
        "release.yml": PLANTED_PUBLISH_WORKFLOW,
    }
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "true" if mutated else "false"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"


@pytest.mark.parametrize("mutated", [False, True])
def test_block_scalar_forwarded_config_skips_release(tmp_path, forge, mutated):
    """A block-scalar forwarded config_file expression is not treated as custom."""
    source = module("release_workflows")
    if mutated:
        source = source.replace(
            'if val in (">", ">-", "|", "|-"):',
            "if False:",
        )
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = {
        "release-automation.yml": BLOCK_SCALAR_FORWARDED_CONFIG_WORKFLOW,
        "release.yml": PLANTED_PUBLISH_WORKFLOW,
    }
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "false" if mutated else "true"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"


@pytest.mark.parametrize("mutated", [False, True])
def test_block_scalar_custom_config_is_detected(tmp_path, forge, mutated):
    """A block-scalar config_file with a custom literal path is treated as custom."""
    source = module("release_workflows")
    if mutated:
        source = source.replace(
            "if in_with:",
            "if False:",
        )
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = {
        "release-automation.yml": BLOCK_SCALAR_CUSTOM_CONFIG_WORKFLOW,
        "release.yml": PLANTED_PUBLISH_WORKFLOW,
    }
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "true" if mutated else "false"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"


@pytest.mark.parametrize("mutated", [False, True])
def test_block_scalar_default_then_runner_not_misclassified(tmp_path, forge, mutated):
    """A runner key after a block-scalar config_file is not mistaken for the config value."""
    source = module("release_workflows")
    if mutated:
        source = source.replace(
            "if in_with:",
            "if False:",
        )
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = {
        "release-automation.yml": BLOCK_SCALAR_DEFAULT_THEN_RUNNER_WORKFLOW,
        "release.yml": PLANTED_PUBLISH_WORKFLOW,
    }
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "false" if mutated else "true"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"


# The repository's own .github/workflows/release-please.yml shape: workflow_call only.
WORKFLOW_CALL_ONLY_WORKFLOW = """name: Release please
on:
  workflow_call:
    inputs:
      runner:
        default: ubuntu-26.04
jobs:
  release-please:
    runs-on: ubuntu-latest
    steps:
      - uses: googleapis/release-please-action@45996ed1f6d02564a971a2fa1b5860e934307cf7
"""
BLOCK_SCALAR_WORKFLOW = f"""name: CI
on: [push]
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - run: |
          uses: googleapis/release-please-action@{HELPER_SHA}
"""
STEP_REUSABLE_WORKFLOW = f"""name: Release
on: [push]
jobs:
  release:
    runs-on: ubuntu-latest
    steps:
      - uses: jellysin/release-helper/.github/workflows/release-please.yml@{HELPER_SHA}
"""
STEP_TWO_LINE_REUSABLE_WORKFLOW = f"""name: Release
on: [push]
jobs:
  release:
    runs-on: ubuntu-latest
    steps:
      - name: Call
        uses: jellysin/release-helper/.github/workflows/release-please.yml@{HELPER_SHA}
"""
# The common two-line step shape: name first, the action on the step's second line.
TWO_LINE_ACTION_WORKFLOW = """name: Release please
on:
  push:
    branches: [main]
jobs:
  release-please:
    runs-on: ubuntu-latest
    steps:
      - name: Release
        uses: googleapis/release-please-action@45996ed1f6d02564a971a2fa1b5860e934307cf7
"""
DORMANT_REUSABLE_WORKFLOW = f"""name: Release automation
on: [push]
jobs:
  release-please:
    if: false
    uses: jellysin/release-helper/.github/workflows/release-please.yml@{HELPER_SHA}
"""
CUSTOM_CONFIG_REUSABLE_WORKFLOW = f"""name: Release automation
on: [push]
jobs:
  release-please:
    uses: jellysin/release-helper/.github/workflows/release-please.yml@{HELPER_SHA}
    with:
      config_file: other-config.json
"""
FORWARDED_CONFIG_REUSABLE_WORKFLOW = f"""name: Release automation
on: [push]
jobs:
  release-please:
    uses: jellysin/release-helper/.github/workflows/release-please.yml@{HELPER_SHA}
    with:
      config_file: ${{{{ inputs.config_file }}}}
"""
EMBEDDED_EXPR_CONFIG_WORKFLOW = f"""name: Release automation
on: [push]
jobs:
  release-please:
    uses: jellysin/release-helper/.github/workflows/release-please.yml@{HELPER_SHA}
    with:
      config_file: path/${{{{ github.ref_name }}}}/release-please-config.json
"""
LITERAL_EXPR_CONFIG_WORKFLOW = f"""name: Release automation
on: [push]
jobs:
  release-please:
    uses: jellysin/release-helper/.github/workflows/release-please.yml@{HELPER_SHA}
    with:
      config_file: ${{{{ 'other-config.json' }}}}
"""
BLOCK_SCALAR_FORWARDED_CONFIG_WORKFLOW = f"""name: Release automation
on: [push]
jobs:
  release-please:
    uses: jellysin/release-helper/.github/workflows/release-please.yml@{HELPER_SHA}
    with:
      config_file: >-
        ${{{{ inputs.config_file }}}}
"""
BLOCK_SCALAR_CUSTOM_CONFIG_WORKFLOW = f"""name: Release automation
on: [push]
jobs:
  release-please:
    uses: jellysin/release-helper/.github/workflows/release-please.yml@{HELPER_SHA}
    with:
      config_file: |-
        custom.json
"""
BLOCK_SCALAR_DEFAULT_THEN_RUNNER_WORKFLOW = f"""name: Release automation
on: [push]
jobs:
  release-please:
    uses: jellysin/release-helper/.github/workflows/release-please.yml@{HELPER_SHA}
    with:
      config_file: >-
        ${{{{ inputs.config_file }}}}
      runner: ubuntu-latest
"""


@pytest.mark.parametrize(
    ("label", "mutation", "workflows"),
    [
        pytest.param(
            "workflow_call_only",
            ("if not workflow_has_allowed_trigger(content, default_branch):", "if False:"),
            {"release-please.yml": WORKFLOW_CALL_ONLY_WORKFLOW},
            id="workflow_call_only",
        ),
        pytest.param(
            "block_scalar",
            (
                "if block_indent is not None and indent > block_indent:",
                "if False and indent > block_indent:",
            ),
            {"ci.yml": BLOCK_SCALAR_WORKFLOW},
            id="block_scalar",
        ),
        pytest.param(
            "step_level",
            (
                'elif own_level and clean.startswith("uses:"):',
                'elif clean.removeprefix("- ").startswith("uses:"):',
            ),
            {
                "release.yml": STEP_REUSABLE_WORKFLOW,
                "release-two-line.yml": STEP_TWO_LINE_REUSABLE_WORKFLOW,
            },
            id="step_level",
        ),
        pytest.param(
            "dormant_job",
            ('if is_literal_false(clean.split(":", 1)[1]):', "if False:"),
            {"release-automation.yml": DORMANT_REUSABLE_WORKFLOW},
            id="dormant_job",
        ),
        pytest.param(
            "custom_config",
            (
                "return bool(reusable_call and not custom_config)",
                "return bool(reusable_call and True)",
            ),
            {"release-automation.yml": CUSTOM_CONFIG_REUSABLE_WORKFLOW},
            id="custom_config",
        ),
        pytest.param(
            "unrelated_reusable",
            (
                "any(target.startswith(w) for w in KNOWN_RELEASE_WORKFLOWS)",
                '"/.github/workflows/" in target',
            ),
            {"ci.yml": UNRELATED_REUSABLE_WORKFLOW},
            id="unrelated_reusable",
        ),
    ],
)
@pytest.mark.parametrize("mutated", [False, True])
def test_non_release_workflow_leaves_skip_false(
    tmp_path, forge, mutated, label, mutation, workflows
):
    source = module("release_workflows")
    if mutated:
        source = source.replace(mutation[0], mutation[1])
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = workflows
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "true" if mutated else "false"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"
    assert ("runs release-please in its own workflow" in done.stdout) is mutated


@pytest.mark.parametrize("mutated", [False, True])
def test_two_line_action_step_skips_release(tmp_path, forge, mutated):
    """The action named on a step's second line, under - name:, sets skip=true."""
    source = module("release_workflows")
    if mutated:
        source = source.replace(
            'r"^(?:-\\s+)?uses:',
            'r"^-\\s+uses:',
        )
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = {"release-please.yml": TWO_LINE_ACTION_WORKFLOW}
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "false" if mutated else "true"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"
    assert ("runs release-please in its own workflow" in done.stdout) is not mutated


INLINE_MAPPING_WORKFLOW = """name: Release please
on: {push: {branches: [main]}}
jobs:
  release-please:
    runs-on: ubuntu-latest
    steps:
      - uses: googleapis/release-please-action@45996ed1f6d02564a971a2fa1b5860e934307cf7
"""
LOCAL_CALLER_WORKFLOW = """name: Release automation
on:
  push:
    branches: [main]
jobs:
  release-please:
    uses: ./.github/workflows/release-please.yml
    secrets: inherit
"""
LOCAL_UNRELATED_CALLER_WORKFLOW = """name: CI
on: [push]
jobs:
  test:
    uses: ./.github/workflows/test.yml
"""


@pytest.mark.parametrize("mutated", [False, True])
def test_inline_mapping_trigger_skips_release(tmp_path, forge, mutated):
    """An inline on: {push: ...} mapping counts as a push trigger."""
    source = module("release_workflows")
    if mutated:
        source = source.replace(
            'ends = ":" if rest.startswith("{") else ",]"',
            'ends = ",]"',
        )
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = {"release-please.yml": INLINE_MAPPING_WORKFLOW}
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "false" if mutated else "true"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"
    assert ("runs release-please in its own workflow" in done.stdout) is not mutated


@pytest.mark.parametrize("mutated", [False, True])
def test_local_call_of_release_workflow_skips_release(tmp_path, forge, mutated):
    """A job-level call of a local workflow that runs release-please sets skip=true."""
    source = module("release_workflows")
    if mutated:
        source = source.replace(
            'if target.removeprefix(LOCAL_WORKFLOW_PREFIX) in flags["local"]:',
            "if False:",
        )
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = {
        "release-automation.yml": LOCAL_CALLER_WORKFLOW,
        "release-please.yml": WORKFLOW_CALL_ONLY_WORKFLOW,
        "ci.yml": LOCAL_UNRELATED_CALLER_WORKFLOW,
        "test.yml": UNRELATED_WORKFLOW,
    }
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "false" if mutated else "true"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"
    assert (
        "runs release-please in its own workflow release-automation.yml;" in done.stdout
    ) is not mutated


INTERMEDIATE_WORKFLOW = """name: Intermediate
on:
  workflow_call:
jobs:
  release:
    uses: ./.github/workflows/release-please.yml
"""
NESTED_CALLER_WORKFLOW = """name: Release automation
on: [push]
jobs:
  release:
    uses: ./.github/workflows/intermediate.yml
"""


@pytest.mark.parametrize("mutated", [False, True])
def test_nested_local_call_of_release_workflow_skips_release(tmp_path, forge, mutated):
    """A push workflow reaching release-please through two local calls sets skip=true."""
    source = module("release_workflows")
    if mutated:
        source = source.replace("for _ in range(10):", "for _ in range(1):")
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = {
        "release-automation.yml": NESTED_CALLER_WORKFLOW,
        "intermediate.yml": INTERMEDIATE_WORKFLOW,
        "release-please.yml": WORKFLOW_CALL_ONLY_WORKFLOW,
    }
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected_skip = "false" if mutated else "true"
    assert outputs == f"skip={expected_skip}\npending=[]\nfrozen=false\n"
    assert (
        "runs release-please in its own workflow release-automation.yml;" in done.stdout
    ) is not mutated


def test_local_call_cycle_leaves_skip_false(tmp_path, forge):
    """Two local workflows calling each other, neither running release-please, end."""
    forge.config = {}
    forge.workflows = {
        "a.yml": NESTED_CALLER_WORKFLOW.replace("intermediate.yml", "b.yml"),
        "b.yml": INTERMEDIATE_WORKFLOW.replace("release-please.yml", "a.yml"),
    }
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=false\npending=[]\nfrozen=false\n"


def test_local_call_of_unrelated_workflow_leaves_skip_false(tmp_path, forge):
    """A job-level call of a local workflow without release-please leaves skip=false."""
    forge.config = {}
    forge.workflows = {
        "ci.yml": LOCAL_UNRELATED_CALLER_WORKFLOW,
        "test.yml": UNRELATED_WORKFLOW,
    }
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=false\npending=[]\nfrozen=false\n"


def test_workflow_count_exceeding_bound_fails(tmp_path, forge):
    """More than 100 workflow files fails naming the bound of 100."""
    forge.config = {}
    forge.workflows = {f"wf{n:03d}.yml": UNRELATED_WORKFLOW for n in range(101)}
    done, _ = settings(tmp_path, forge)
    assert done.returncode != 0
    assert "100" in done.stdout


def test_workflow_count_at_bound_succeeds(tmp_path, forge):
    """Exactly 100 workflow files does not trigger the bound error."""
    forge.config = {}
    forge.workflows = {f"wf{n:03d}.yml": UNRELATED_WORKFLOW for n in range(100)}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=false\npending=[]\nfrozen=false\n"


def test_unrelated_workflow_leaves_skip_false(tmp_path, forge):
    """Workflows without release-please-action keep skip=false."""
    forge.config = {}
    forge.workflows = {"ci.yml": UNRELATED_WORKFLOW}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=false\npending=[]\nfrozen=false\n"
    assert "runs release-please in its own workflow" not in done.stdout


def test_missing_workflows_directory_leaves_skip_false(tmp_path, forge):
    """A 404 on .github/workflows leaves skip=false."""
    forge.config = {}
    forge.workflows = None
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=false\npending=[]\nfrozen=false\n"
    assert "runs release-please in its own workflow" not in done.stdout


def test_without_reads_own_release_the_skip_stays_false(tmp_path, forge):
    """The mutant where reads_own_release returns False leaves skip=false in the planted case."""
    mutant = module().replace(
        "def reads_own_release(api_url, repo, token):",
        "def reads_own_release(api_url, repo, token):\n    return False",
    )
    assert mutant != module()
    forge.config = {}
    forge.workflows = {"release-please.yml": PLANTED_WORKFLOW}
    done, outputs = settings(tmp_path, forge, source=mutant)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=false\npending=[]\nfrozen=false\n"
    assert "runs release-please in its own workflow" not in done.stdout


def test_a_failed_release_pull_request_attempt_runs_once_more():
    """A forge Server Error on the release pull request (k8s run 43262049834) gets a second
    attempt after a wait, and only the second attempt can fail the job (record 0080)."""
    found = ciwf.load(TRAIN)["jobs"]["release"]["steps"]
    named = {s.get("name"): s for s in found}
    first = named["Open or update the release pull request"]
    wait = named["Wait before the second release pull request attempt"]
    second = named["Open or update the release pull request, second attempt"]
    failed = "steps.release-pr.outcome == 'failure'"
    assert first["id"] == "release-pr"
    assert first.get("continue-on-error") is True
    assert wait["if"] == failed and wait["run"].strip() == "sleep 30"
    assert second["if"] == failed
    assert "continue-on-error" not in second
    assert (second["uses"], second["with"]) == (first["uses"], first["with"])
    order = [s.get("name") for s in found]
    assert order.index(first["name"]) + 1 == order.index(wait["name"])
    assert order.index(wait["name"]) + 1 == order.index(second["name"])


def push_workflow(trigger: str) -> str:
    """Keep the planted release job while varying only its event declaration."""
    return f"name: Release\n{trigger}\njobs:\n" + PLANTED_WORKFLOW.split("jobs:\n", 1)[1]


PUSH_EXCLUSIONS = [
    pytest.param("main", "branches: [release]", id="other-branch"),
    pytest.param("main", "branches-ignore: [main]", id="ignored-default"),
    pytest.param("main", "tags: ['v*']", id="tags-only"),
    pytest.param("main", "tags-ignore: ['v*']", id="tags-ignore-only"),
    pytest.param("main", "branches: ['**', '!main']", id="negative-last"),
    pytest.param("trunk/main", "branches: ['*']", id="star-stops-at-slash"),
    pytest.param("main", "branches:\n    - release", id="compact-sequence"),
    pytest.param("trunk", "branches: [main]", id="different-default"),
]


@pytest.mark.parametrize(("branch", "filters"), PUSH_EXCLUSIONS)
def test_planted_push_filter_allows_train_release(tmp_path, forge, branch, filters):
    """A release writer excluded from the default branch leaves release creation to the train."""
    forge.config = {}
    forge.default_branch = branch
    forge.workflows = {"release.yml": push_workflow(f"on:\n  push:\n    {filters}")}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=false\npending=[]\nfrozen=false\n", outputs
    assert "runs release-please in its own workflow" not in done.stdout


@pytest.mark.parametrize(
    ("branch", "trigger"),
    [
        pytest.param("main", "on:\n  push:\n    branches: [main]", id="default-branch"),
        pytest.param("main", "on:\n  push:\n    branches: ['ma*']", id="star-match"),
        pytest.param("main", "on:\n  push:\n    branches-ignore: [release]", id="ignore-other"),
        pytest.param(
            "main", "on:\n  push:\n    branches: ['**', '!main', 'main']", id="positive-last"
        ),
        pytest.param("trunk", "on:\n  push:\n    branches: [trunk]", id="trunk-default"),
        pytest.param(
            "main", "on:\n  push:\n    branches: [main]\n    paths: [src/**]", id="paths-ignored"
        ),
        pytest.param("main", "on:\n  push:\n    tags: ['v*']\n  workflow_dispatch:", id="dispatch"),
        pytest.param("main", "on: push", id="inline-name"),
        pytest.param("main", "on: [push]", id="inline-list"),
        pytest.param("main", "on: {push: {branches: [release]}}", id="inline-mapping"),
        pytest.param("main", "on:\n  push:", id="empty-push"),
        pytest.param("main", "on:\n  push: {}", id="empty-mapping"),
        pytest.param("main", "on:\n  push: null", id="null-push"),
        pytest.param("main", "on:\n  push:\n    paths: [src/**]", id="paths-only"),
        pytest.param("main", "on:\n  schedule:\n    - cron: '0 0 * * *'", id="schedule"),
        pytest.param("main", "on:\n  workflow_run:\n    workflows: [CI]", id="workflow-run"),
    ],
)
def test_push_trigger_controls_skip_train_release(tmp_path, forge, branch, trigger):
    """Admitted default-branch pushes and other allowed events retain the release writer."""
    forge.config = {}
    forge.default_branch = branch
    forge.workflows = {"release.yml": push_workflow(trigger)}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=true\npending=[]\nfrozen=false\n"


UNDECIDABLE_FILTERS = [
    pytest.param("branches: ['ma?']", id="question-mark"),
    pytest.param("branches: ['ma+']", id="plus"),
    pytest.param("branches: ['m[ab]in']", id="character-class"),
    pytest.param("branches: ['ma\\in']", id="backslash"),
    pytest.param("branches: [refs/heads/main]", id="refs-prefix"),
    pytest.param("branches: *release", id="alias"),
    pytest.param("branches: &release [other]", id="anchor"),
    pytest.param("branches: !!str other", id="yaml-tag"),
    pytest.param("branches: [*release]", id="list-alias"),
    pytest.param("branches:\n      - &release other", id="sequence-anchor"),
    pytest.param("branches:\n      - !!str other", id="sequence-tag"),
    pytest.param("branches: [release]\n    branches-ignore: [main]", id="both-branch-filters"),
    pytest.param("branches-ignore: ['!release']", id="ignore-negation"),
    pytest.param("branches: |\n      release", id="block-scalar"),
    pytest.param("branches: {name: release}", id="child-mapping"),
    pytest.param("branches:\n      name: release", id="block-child-mapping"),
    pytest.param("branches: ['other branch']", id="space"),
    pytest.param("branches: ['!!main']", id="double-negation"),
    pytest.param("tags: ['v?']", id="undecidable-tag"),
    pytest.param("branches: ['!refs/heads/main']", id="negative-refs-prefix"),
]


@pytest.mark.parametrize("filters", UNDECIDABLE_FILTERS)
def test_undecidable_push_filter_keeps_counting(tmp_path, forge, filters):
    """Unsupported syntax preserves the existing protection against a second release."""
    forge.config = {}
    forge.workflows = {"release.yml": push_workflow(f"on:\n  push:\n    {filters}")}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=true\npending=[]\nfrozen=false\n"


@pytest.mark.parametrize(
    ("filters", "skip"),
    [
        pytest.param("branches: main # comment", True, id="scalar"),
        pytest.param("branches: 'release' # comment", False, id="quoted-scalar"),
        pytest.param("branches: [release, 'main', \"other\"] # comment", True, id="flow-list"),
        pytest.param("branches:\n      - release\n      - 'main' # comment", True, id="sequence"),
        pytest.param('branches:\n    - release\n    - "main"', True, id="compact-sequence"),
        pytest.param("branches: ['**']", True, id="globstar"),
        pytest.param("branches: []", False, id="empty-branches"),
        pytest.param("branches-ignore: []", True, id="empty-ignore"),
        pytest.param("branches: [main]\n    tags: ['v*']", True, id="branch-and-tag"),
        pytest.param(
            "branches: [release]\n    paths: |\n      branches: [main]",
            False,
            id="ignored-block-scalar",
        ),
        pytest.param("branches: [release]\n" + "    # comment\n" * 2, False, id="comments"),
        pytest.param("branches: [" + ",".join(["release"] * 200) + "]", False, id="200-patterns"),
        pytest.param("branches: [" + ",".join(["release"] * 201) + "]", True, id="201-patterns"),
    ],
)
def test_push_filter_values_and_bounds(tmp_path, forge, filters, skip):
    forge.config = {}
    forge.workflows = {"release.yml": push_workflow(f"on:\n  push:\n    {filters}")}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == f"skip={str(skip).lower()}\npending=[]\nfrozen=false\n"


@pytest.mark.parametrize(
    "branch", [None, "", 7, [], {}], ids=["null", "empty", "int", "list", "map"]
)
def test_invalid_default_branch_fails_without_outputs(tmp_path, forge, branch):
    forge.config = {}
    forge.workflows = {"release.yml": PLANTED_WORKFLOW}
    forge.default_branch = branch
    done, outputs = settings(tmp_path, forge)
    assert done.returncode != 0
    assert "default_branch" in done.stdout
    assert outputs == ""
    assert forge.repo_reads == 1


def test_absent_default_branch_fails_without_outputs(tmp_path, forge):
    forge.config = {}
    forge.workflows = {"release.yml": PLANTED_WORKFLOW}
    del forge.default_branch
    done, outputs = settings(tmp_path, forge)
    assert done.returncode != 0
    assert "default_branch" in done.stdout
    assert outputs == ""


def test_failed_repository_read_fails_without_outputs(tmp_path, forge):
    forge.config = {}
    forge.workflows = {"release.yml": PLANTED_WORKFLOW}
    forge.repo_error = True
    done, outputs = settings(tmp_path, forge)
    assert done.returncode != 0
    assert "HTTP 500" in done.stdout
    assert outputs == ""
    assert forge.repo_reads == 1


@pytest.mark.parametrize("workflows", [None, {}, {"notes.md": "not a workflow"}])
def test_no_workflow_files_reads_no_repository(tmp_path, forge, workflows):
    forge.config = {}
    forge.workflows = workflows
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=false\npending=[]\nfrozen=false\n"
    assert forge.repo_reads == 0


def test_workflow_files_read_repository_once(tmp_path, forge):
    forge.config = {}
    forge.workflows = {"ci.yml": UNRELATED_WORKFLOW, "release.yml": PLANTED_WORKFLOW}
    done, _ = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert forge.repo_reads == 1


REVIEW_FILTER_CASES = [
    pytest.param('"branches": [main]', True, id="double-quoted-branch"),
    pytest.param("branches : [main]", True, id="spaced-branch"),
    pytest.param("'branches': [main]", True, id="single-quoted-branch"),
    pytest.param("types: [x]", True, id="unknown-key"),
    pytest.param("not-a-mapping", True, id="unparsed-child"),
    pytest.param("\"branches': [main]", True, id="mismatched-key-quotes"),
    pytest.param('"branches": [dev]', False, id="quoted-other-branch"),
    pytest.param("paths: [src/**]", False, id="paths-with-tags-only"),
    pytest.param("'paths-ignore' : [src/**]", False, id="quoted-paths-with-tags-only"),
    pytest.param("branches: # note: |\n      - main", True, id="literal-comment"),
    pytest.param("branches: # note: >\n      - main", True, id="folded-comment"),
    pytest.param("branches:", True, id="null-branches-with-tags"),
    pytest.param("branches: []", False, id="empty-branches-with-tags"),
]


@pytest.mark.parametrize(("filters", "skip"), REVIEW_FILTER_CASES)
def test_review_push_filter_keys(tmp_path, forge, filters, skip):
    """Every child key is understood or keeps the push counting as unknown."""
    forge.config = {}
    forge.workflows = {
        "release.yml": push_workflow(f"on:\n  push:\n    {filters}\n    tags: ['v*']")
    }
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == f"skip={str(skip).lower()}\npending=[]\nfrozen=false\n"


@pytest.mark.parametrize(
    "trigger",
    [
        pytest.param("on: # note: >\n  push:", id="on-folded-comment"),
        pytest.param("on: # note: |\n  push:", id="on-literal-comment"),
        pytest.param("on:\n  push:\n    branches:", id="null-branches-without-tags"),
    ],
)
def test_review_trigger_shapes(tmp_path, forge, trigger):
    """Comment text and null filters cannot prove that a push excludes the branch."""
    forge.config = {}
    forge.workflows = {"release.yml": push_workflow(trigger)}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == "skip=true\npending=[]\nfrozen=false\n"


@pytest.mark.parametrize("header", ["run: |", "run: |  # c", "run: >  # c"])
def test_review_trigger_lines_hide_scalar_body(header):
    """Real scalar headers still hide event-like text after comment removal."""
    path = ROOT / "tools/release_workflows.py"
    spec = importlib.util.spec_from_file_location("release_workflows", path)
    assert spec is not None and spec.loader is not None
    labels = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(labels)
    lines = [header, "  push:", "    branches: [main]", "on:", "  pull_request:"]
    assert list(labels.trigger_lines(lines)) == [
        (0, header.split("  #", 1)[0]),
        (0, "on:"),
        (2, "pull_request:"),
    ]


def window_push_workflow(closed: bool, compact: bool = False) -> str:
    """Place the release job before on: and the branch admission at the window boundary."""
    prefix = "name: Release\njobs:\n" + PLANTED_WORKFLOW.split("jobs:\n", 1)[1]
    item_indent = "    " if compact else "      "
    prefix += f"on:\n  push:\n    branches:\n{item_indent}- dev\n"
    if closed:
        prefix += "permissions: {}\n"
    padding = 5000 - len(prefix.splitlines())
    suffix = "# after window\n" if closed else f"{item_indent}- main\n"
    return prefix + "      # padding\n" * padding + suffix


@pytest.mark.parametrize("closed", [False, True], ids=["cut", "closed"])
@pytest.mark.parametrize("compact", [False, True], ids=["ordinary", "compact"])
def test_review_push_filter_window(tmp_path, forge, closed, compact):
    """A cut push is unknown; an already closed push still excludes the default branch."""
    forge.config = {}
    workflow = window_push_workflow(closed, compact)
    assert workflow.splitlines()[5000].strip() == ("# after window" if closed else "- main")
    forge.workflows = {"release.yml": workflow}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == f"skip={str(not closed).lower()}\npending=[]\nfrozen=false\n"


def window_event_workflow(late_on: bool, truncated: bool) -> str:
    """Close push before the window ends, or place the entire on: beyond it."""
    prefix = "name: Release\njobs:\n" + PLANTED_WORKFLOW.split("jobs:\n", 1)[1]
    if not late_on:
        prefix += "on:\n  push:\n    branches: [dev]\n  pull_request:\n"
    suffix = "on:\n  pull_request:\n" if late_on else "  workflow_dispatch:\n"
    if not truncated and not late_on:
        suffix = ""
    padding = 5000 - len(prefix.splitlines()) - (0 if truncated else len(suffix.splitlines()))
    return prefix + "# padding\n" * padding + suffix


@pytest.mark.parametrize("truncated", [False, True], ids=["complete", "cut"])
@pytest.mark.parametrize("late_on", [False, True], ids=["closed-push", "late-on"])
def test_review_event_window(tmp_path, forge, late_on, truncated):
    """An open on: or an unseen on: stays unknown only when the file exceeds the window."""
    workflow = window_event_workflow(late_on, truncated)
    assert (len(workflow.splitlines()) > 5000) is truncated
    assert truncated or len(workflow.splitlines()) == 5000
    if truncated:
        assert workflow.splitlines()[5000] == ("on:" if late_on else "  workflow_dispatch:")
    forge.config = {}
    forge.workflows = {"release.yml": workflow}
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    assert outputs == f"skip={str(truncated).lower()}\npending=[]\nfrozen=false\n"


@pytest.mark.parametrize(
    ("mutation", "workflow"),
    [
        pytest.param(
            (
                (
                    'if key not in ("branches", "branches-ignore", "tags", "tags-ignore"):\n'
                    "            return None"
                ),
                (
                    'if key not in ("branches", "branches-ignore", "tags", "tags-ignore"):\n'
                    "            continue"
                ),
            ),
            push_workflow("on:\n  push:\n    types: [x]\n    tags: ['v*']"),
            id="unknown-key-refusal",
        ),
        pytest.param(
            ("return None if truncated else events", "return events"),
            window_push_workflow(False),
            id="window-cut-refusal",
        ),
        pytest.param(
            ("BLOCK_SCALAR_RE.search(clean)", "BLOCK_SCALAR_RE.search(line)"),
            push_workflow("on: # note: >\n  push:"),
            id="comment-scalar-refusal",
        ),
        pytest.param(
            (
                "return values or None\n\n\ndef filter_patterns",
                "return values\n\n\ndef filter_patterns",
            ),
            push_workflow("on:\n  push:\n    branches:\n    tags: ['v*']"),
            id="null-sequence-refusal",
        ),
        pytest.param(
            (
                "return truncated\n\n\ndef workflow_has_allowed_trigger",
                "return False\n\n\ndef workflow_has_allowed_trigger",
            ),
            window_event_workflow(False, True),
            id="open-event-window-refusal",
        ),
    ],
)
@pytest.mark.parametrize("mutated", [False, True])
def test_review_push_filter_mutations_flip_planted_oracle(
    tmp_path, forge, mutation, workflow, mutated
):
    """Removing each refusal flips a planted case away from its fixed oracle."""
    source = module("release_workflows")
    if mutation[0] == "return None if truncated else events":
        # Isolate the push guard from the new, independently tested on: window fallback.
        fallback = "return truncated\n\n\ndef workflow_has_allowed_trigger"
        assert source.count(fallback) == 1
        source = source.replace(fallback, "return False\n\n\ndef workflow_has_allowed_trigger")
    assert source.count(mutation[0]) == 1
    if mutated:
        source = source.replace(*mutation)
        assert source != module("release_workflows")
    forge.config = {}
    forge.workflows = {"release.yml": workflow}
    done, outputs = settings(tmp_path, forge, workflow_source=source)
    assert done.returncode == 0, done.stdout + done.stderr
    expected = "skip=true\npending=[]\nfrozen=false\n"
    if mutated:
        with pytest.raises(AssertionError):
            assert outputs == expected
        assert outputs == "skip=false\npending=[]\nfrozen=false\n"
    else:
        assert outputs == expected


@pytest.mark.parametrize(
    ("mutation", "branch", "filters", "skip"),
    [
        pytest.param(
            (
                "return push_runs_on_branch(following, indent, default_branch, truncated)",
                "return True",
            ),
            "main",
            "branches: [release]",
            False,
            id="filters-ignored",
        ),
        pytest.param(
            ('.replace(r"\\*", "[^/]*")', '.replace(r"\\*", ".*")'),
            "trunk/main",
            "branches: ['*']",
            False,
            id="star-crosses-slash",
        ),
        pytest.param(
            ('included = not pattern.startswith("!")', 'return not pattern.startswith("!")'),
            "main",
            "branches: ['**', '!main']",
            False,
            id="first-match-wins",
        ),
        pytest.param(
            ('return not ({"tags", "tags-ignore"} & filters.keys())', "return True"),
            "main",
            "tags: ['v*']",
            False,
            id="tags-only-counts",
        ),
        pytest.param(
            (
                "default_branch = read_default_branch(api_url, repo, token)",
                'default_branch = "main"',
            ),
            "trunk",
            "branches: [main]",
            False,
            id="hardcoded-main",
        ),
        pytest.param(
            (
                (
                    'if filters is None or {"branches", "branches-ignore"} <= filters.keys():\n'
                    "        return True"
                ),
                (
                    'if filters is None or {"branches", "branches-ignore"} <= filters.keys():\n'
                    "        return False"
                ),
            ),
            "main",
            "branches: ['ma?']",
            True,
            id="undecidable-excluded",
        ),
        pytest.param(
            (
                "filters[key] = patterns",
                'filters["branches" if key == "branches-ignore" else key] = patterns',
            ),
            "main",
            "branches-ignore: [main]",
            False,
            id="ignore-read-as-branches",
        ),
    ],
)
@pytest.mark.parametrize("mutated", [False, True])
def test_push_filter_mutations_flip_planted_oracle(
    tmp_path, forge, mutation, branch, filters, skip, mutated
):
    """Every mutation flips a specific release decision and fails the fixed-behavior oracle."""
    module_name = (
        "release_labels"
        if mutation[0] == "default_branch = read_default_branch(api_url, repo, token)"
        else "release_workflows"
    )
    source = module(module_name)
    assert source.count(mutation[0]) == 1
    if mutated:
        source = source.replace(*mutation)
        assert source != module(module_name)
    forge.config = {}
    forge.default_branch = branch
    forge.workflows = {"release.yml": push_workflow(f"on:\n  push:\n    {filters}")}
    done, outputs = settings(
        tmp_path,
        forge,
        source=source if module_name == "release_labels" else None,
        workflow_source=source if module_name == "release_workflows" else None,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    expected = f"skip={str(skip).lower()}\npending=[]\nfrozen=false\n"
    if mutated:
        with pytest.raises(AssertionError):
            assert outputs == expected
        assert outputs == f"skip={str(not skip).lower()}\npending=[]\nfrozen=false\n"
    else:
        assert outputs == expected


# ADR-0098: an untrusted artifact becomes a bounded release plan before token minting.
def plan_env(tmp_path, forge, payload=None):
    path = tmp_path / "releases.json"
    if payload is not None:
        path.write_text(json.dumps(payload), encoding="utf-8")
    return {
        "GITHUB_API_URL": forge.url,
        "TRAIN_RUN_ID": "123",
        "TRAIN_WORKFLOW": "merge-train.yml",
        "REPOSITORY": "fleet/app",
        "MAX_PARALLEL": "3",
        "FILE": str(path),
        "GITHUB_OUTPUT": str(tmp_path / "plan-output"),
    }


def plan_payload(releases=None, hold="hold,planted"):
    return {
        "format": 1,
        "hold_labels": hold,
        "releases": [{"owner": "Fleet", "name": "App"}] if releases is None else releases,
    }


def run_plan(env):
    import release_plan

    return release_plan.main(["release_plan.py", "plan"], env)


def plan_output(env):
    return dict(line.split("=", 1) for line in Path(env["GITHUB_OUTPUT"]).read_text().splitlines())


@pytest.mark.parametrize("releases", [[{"owner": "Fleet", "name": "App"}], []])
def test_plan_valid_file(tmp_path, forge, releases):
    env = plan_env(tmp_path, forge, plan_payload(releases))
    assert run_plan(env) == 0
    assert plan_output(env) == {
        "releases": json.dumps(releases, separators=(",", ":")),
        "hold_labels": "hold,planted",
    }


@pytest.mark.parametrize("conclusion", ["cancelled", "skipped", "timed_out", "neutral", ""])
def test_plan_ignores_other_conclusions(tmp_path, forge, capsys, conclusion):
    forge.train_run.update(status="completed", conclusion=conclusion)
    env = plan_env(tmp_path, forge)
    assert run_plan(env) == 0
    assert plan_output(env) == {"releases": "[]", "hold_labels": ""}
    assert f"::notice::train run conclusion {conclusion!r}" in capsys.readouterr().out


def test_plan_absent_file(tmp_path, forge, capsys):
    env = plan_env(tmp_path, forge)
    assert run_plan(env) == 0
    assert plan_output(env) == {"releases": "[]", "hold_labels": ""}
    assert "train run uploaded no release list" in capsys.readouterr().out


@pytest.mark.parametrize(
    "key,value",
    [
        pytest.param("path", ".github/workflows/other.yml", id="other-path"),
        pytest.param("event", "pull_request", id="pull-request"),
        pytest.param("head_branch", "topic", id="other-branch"),
        pytest.param("repository", {"full_name": "other/repo"}, id="other-repository"),
        pytest.param("repository", {"full_name": None}, id="null-repository-name"),
        pytest.param("repository", None, id="null-repository"),
        pytest.param("status", "queued", id="queued"),
    ],
)
def test_plan_refuses_untrusted_run(tmp_path, forge, capsys, key, value):
    forge.train_run[key] = value
    env = plan_env(tmp_path, forge)
    # Run validation must refuse even before reading a malformed artifact.
    Path(env["FILE"]).write_text("{")
    assert run_plan(env) == 1
    expected = {
        "path": "path must match",
        "event": "event must be schedule or workflow_dispatch",
        "head_branch": "head branch must be the default branch",
        "repository": "repository must be the caller repository",
        "status": "status must be in_progress or completed",
    }
    assert expected[key] in capsys.readouterr().out
    assert not Path(env["GITHUB_OUTPUT"]).exists()


@pytest.mark.parametrize(
    "parallel,rc", [("0", 3), ("1", 0), ("3", 0), ("4", 3), ("1.5", 3), ("two", 3), ("", 3)]
)
def test_plan_parallel_boundaries(tmp_path, forge, capsys, parallel, rc):
    env = plan_env(tmp_path, forge, plan_payload()) | {"MAX_PARALLEL": parallel}
    assert run_plan(env) == rc
    if rc:
        assert "release_max_parallel" in capsys.readouterr().out


@pytest.mark.parametrize(
    "payload",
    [
        [],
        {},
        {"format": 1, "hold_labels": ""},
        plan_payload() | {"extra": 1},
        plan_payload() | {"format": 2},
        plan_payload() | {"format": True},
        plan_payload() | {"hold_labels": 2},
        plan_payload(hold="x\ny"),
        plan_payload(hold="x\ry"),
        plan_payload() | {"releases": {}},
        plan_payload(["fleet/app"]),
        plan_payload([{"owner": "a"}]),
        plan_payload([{"owner": "a", "name": "b", "extra": 1}]),
        plan_payload([{"owner": "-a", "name": "b"}]),
        plan_payload([{"owner": "a", "name": "bad/name"}]),
        plan_payload([{"owner": "a", "name": "."}]),
        plan_payload([{"owner": "a", "name": ".."}]),
        plan_payload([{"owner": 1, "name": "b"}]),
        plan_payload([{"owner": "a", "name": None}]),
        plan_payload([{"owner": "A", "name": "B"}, {"owner": "a", "name": "b"}]),
    ],
)
def test_plan_refuses_invalid_payload(tmp_path, forge, capsys, payload):
    env = plan_env(tmp_path, forge, payload)
    assert run_plan(env) == 1
    assert "::error" in capsys.readouterr().out
    assert not Path(env["GITHUB_OUTPUT"]).exists()


@pytest.mark.parametrize("count,rc", [(256, 0), (257, 1)])
def test_plan_repository_count_boundary(tmp_path, forge, count, rc):
    env = plan_env(
        tmp_path, forge, plan_payload([{"owner": "a", "name": f"r{i}"} for i in range(count)])
    )
    assert run_plan(env) == rc


@pytest.mark.parametrize("length,rc", [(39, 0), (40, 1)])
def test_plan_owner_length_boundary(tmp_path, forge, length, rc):
    env = plan_env(tmp_path, forge, plan_payload([{"owner": "a" * length, "name": "b"}]))
    assert run_plan(env) == rc


@pytest.mark.parametrize("length,rc", [(1, 0), (100, 0), (0, 1), (101, 1)])
def test_plan_name_length_boundary(tmp_path, forge, length, rc):
    env = plan_env(tmp_path, forge, plan_payload([{"owner": "a", "name": "b" * length}]))
    assert run_plan(env) == rc


@pytest.mark.parametrize("length,rc", [(4096, 0), (4097, 1)])
def test_plan_hold_length_boundary(tmp_path, forge, length, rc):
    assert run_plan(plan_env(tmp_path, forge, plan_payload(hold="a" * length))) == rc


@pytest.mark.parametrize("error", [ValueError, RuntimeError])
@pytest.mark.parametrize(
    "raw,valid",
    [
        pytest.param("x" * 4096, True, id="boundary"),
        pytest.param("x" * 4097, False, id="oversize"),
        pytest.param("x\ny", False, id="newline"),
        pytest.param("x\ry", False, id="return"),
    ],
)
def test_check_hold_labels(raw, valid, error):
    """Share the inclusive bound and line refusal with the caller's error class."""
    from release_workflows import check_hold_labels

    if valid:
        assert check_hold_labels(raw, error) is raw
    else:
        with pytest.raises(error, match="hold_labels") as caught:
            check_hold_labels(raw, error)
        assert caught.type is error


def test_plan_accepts_failed_sweep(tmp_path, forge):
    forge.train_run.update(status="completed", conclusion="failure", event="workflow_dispatch")
    env = plan_env(tmp_path, forge, plan_payload())
    assert run_plan(env) == 0
    assert json.loads(plan_output(env)["releases"])


def test_plan_refuses_malformed_json(tmp_path, forge, capsys):
    env = plan_env(tmp_path, forge, plan_payload())
    Path(env["FILE"]).write_text("{")
    assert run_plan(env) == 1
    assert "::error" in capsys.readouterr().out


@pytest.mark.parametrize("damage", ["directory", "encoding", "oversize"])
def test_plan_read_failures_are_errors(tmp_path, forge, capsys, damage):
    env = plan_env(tmp_path, forge)
    path = Path(env["FILE"])
    if damage == "directory":
        path.mkdir()
    elif damage == "encoding":
        path.write_bytes(b"\xff")
    else:
        path.write_text(json.dumps(plan_payload()) + " " * (1024 * 1024))
    assert run_plan(env) == 1
    assert "::error" in capsys.readouterr().out


def test_plan_empty_list_notice(tmp_path, forge, capsys):
    env = plan_env(tmp_path, forge, plan_payload([]))
    assert run_plan(env) == 0
    assert "::notice::no repository named" in capsys.readouterr().out


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
@pytest.mark.parametrize("status", ["in_progress", "completed"])
def test_plan_reads_train_run(tmp_path, forge, event, status):
    forge.default_branch = "trunk"
    forge.train_run.update(event=event, status=status, conclusion="success", head_branch="trunk")
    env = plan_env(tmp_path, forge, plan_payload())
    assert run_plan(env) == 0
    assert json.loads(plan_output(env)["releases"])
    assert forge.requests == ["/repos/fleet/app/actions/runs/123", "/repos/fleet/app"]


def dispatch_env(forge):
    return {
        "GITHUB_API_URL": forge.url,
        "REPOSITORY": "fleet/app",
        "TRAIN_RUN_ID": "123",
        "RELEASE_WORKFLOW": "merge-train-release.yml",
        "ARTIFACT_ID": "456",
    }


def run_dispatch(env):
    import release_plan

    return release_plan.main(["release_plan.py", "dispatch"], env)


@pytest.mark.parametrize("status", [204, 200])
def test_dispatch_starts_one_release_run(forge, status):
    forge.dispatch_status = status
    forge.default_branch = "trunk"
    assert run_dispatch(dispatch_env(forge)) == 0
    assert forge.requests == ["/repos/fleet/app"]
    assert forge.dispatches == [
        (
            "/repos/fleet/app/actions/workflows/merge-train-release.yml/dispatches",
            {"ref": "trunk", "inputs": {"train_run_id": "123", "artifact_id": "456"}},
        )
    ]


def test_dispatch_missing_caller_names_template(forge, capsys):
    forge.dispatch_status = 404
    assert run_dispatch(dispatch_env(forge)) == 1
    output = capsys.readouterr().out
    assert ".github/workflows/merge-train-release.yml" in output
    assert "default branch" in output
    assert "templates/callers/merge-train-release.yml.tmpl" in output
    assert len(forge.dispatches) == 1


def test_dispatch_invalid_caller_keeps_forge_detail(forge, capsys):
    forge.dispatch_status = 422
    forge.dispatch_detail = "Unexpected inputs provided: train_run_id"
    assert run_dispatch(dispatch_env(forge)) == 1
    assert forge.dispatch_detail in capsys.readouterr().out
    assert len(forge.dispatches) == 1


def test_dispatch_server_error_is_never_retried(forge, capsys):
    forge.dispatch_status = 500
    assert run_dispatch(dispatch_env(forge)) == 1
    assert "HTTP 500" in capsys.readouterr().out
    assert len(forge.dispatches) == 1


@pytest.mark.parametrize(
    "command,key", [("dispatch", "RELEASE_WORKFLOW"), ("plan", "TRAIN_WORKFLOW")]
)
@pytest.mark.parametrize("name", ["", "a/b.yml", "../x.yml", ".x.yml", "x.txt", "x.yml\n"])
def test_release_commands_refuse_workflow_names_before_requests(
    tmp_path, forge, command, key, name
):
    env = dispatch_env(forge) if command == "dispatch" else plan_env(tmp_path, forge)
    env[key] = name
    assert (run_dispatch(env) if command == "dispatch" else run_plan(env)) == 1
    assert forge.requests == [] and forge.dispatches == []


@pytest.mark.parametrize("command", ["dispatch", "plan"])
@pytest.mark.parametrize("run_id", ["", "01", "1a", "-1", "0", "١", "1\n"])
def test_release_commands_refuse_run_ids_before_requests(tmp_path, forge, command, run_id):
    env = dispatch_env(forge) if command == "dispatch" else plan_env(tmp_path, forge)
    env["TRAIN_RUN_ID"] = run_id
    assert (run_dispatch(env) if command == "dispatch" else run_plan(env)) == 1
    assert forge.requests == [] and forge.dispatches == []


@pytest.mark.parametrize("name", ["a.yml", "A_1-2.yaml", "x..y.yml"])
def test_dispatch_accepts_workflow_filename_boundaries(forge, name):
    env = dispatch_env(forge) | {"RELEASE_WORKFLOW": name}
    assert run_dispatch(env) == 0
    assert forge.dispatches[0][0].endswith(f"/{name}/dispatches")


def test_plan_missing_identified_artifact_is_error(tmp_path, forge, capsys):
    env = plan_env(tmp_path, forge) | {"ARTIFACT_ID": "456"}
    assert run_plan(env) == 1
    output = capsys.readouterr().out
    assert "::error" in output and "456" in output
    assert not Path(env["GITHUB_OUTPUT"]).exists()


@pytest.mark.parametrize(
    "command,artifact_id",
    [
        ("dispatch", ""),
        ("dispatch", "01"),
        ("plan", "01"),
        ("dispatch", "0"),
        ("dispatch", "١"),
        ("plan", "1\n"),
    ],
)
def test_artifact_id_refused_before_requests(tmp_path, forge, command, artifact_id):
    env = dispatch_env(forge) if command == "dispatch" else plan_env(tmp_path, forge)
    env["ARTIFACT_ID"] = artifact_id
    assert (run_dispatch(env) if command == "dispatch" else run_plan(env)) == 1
    assert forge.requests == [] and forge.dispatches == []


def test_plan_identified_empty_list_is_valid(tmp_path, forge):
    env = plan_env(tmp_path, forge, plan_payload([])) | {"ARTIFACT_ID": "1"}
    assert run_plan(env) == 0
    assert plan_output(env)["releases"] == "[]"


CURRENT_BRANCH = "release-please--branches--main--components--app"
UPDATED = "updated.nodes"
OLD_UPDATE = {
    "updatedAt": "2026-12-01T11:44:59Z",
    "lastEditedAt": None,
    "mergedAt": "2026-12-01T08:00:00Z",
    "baseRefName": "main",
    "mergeCommit": {"oid": "c" * 40},
}
RECENT_UPDATE = OLD_UPDATE | {"updatedAt": "2026-12-01T11:45:00Z"}
TIP_UPDATE = OLD_UPDATE | {"updatedAt": "2026-12-01T12:30:00Z", "mergeCommit": {"oid": COMMIT_A}}
WAITING_RELEASE = open_release_pull(10, (PENDING,), CURRENT_BRANCH) | {
    "state": "closed",
    "merged_at": "2026-11-30T12:00:00Z",
    "merge_commit_sha": "d" * 40,
}
NEW_NOTES = "## [1.0.0](https://example.test/compare) (2026-12-01)\n\n\n### Features\n\n* new"
OLD_NOTES = "## 0.9.0 (2026-11-01)\n\n\n### Bug Fixes\n\n* old"
RELEASE_BODY = "Opened by a bot\n---\n\n\n{}\n\n---\nA line of a reviewer"
# One planted difference per case: the place in the forge state, what happens to it, and the value.
CURRENT_RELEASE_CHANGES = {
    "current": None,
    "new-base": ("tip.target.oid", "set", "c" * 40),
    "fork": ("candidate.isCrossRepository", "set", True),
    "head": ("candidate.headRefOid", "set", "c" * 40),
    "parent": ("commit.parents.nodes", "add", [{"oid": "b" * 40}]),
    "unsigned": ("commit.signature.isValid", "set", False),
    "author": ("commit.author", "set", None),
    "signer": ("commit.signature.signer", "set", None),
    "multiple": ("nodes", "add", [None]),
    "other-package": ("config.packages.lib", "set", {}),
    "component": ("pulls.0.head.ref", "set", CURRENT_BRANCH + "-old"),
    "branch": ("tip.name", "set", "other"),
    "pending": ("pulls.0.labels", "set", []),
    "no-parent": ("commit.parents.nodes", "set", []),
    "second-commit": ("commit.parents.nodes", "set", [{"oid": "c" * 40}]),
    "merged-pending": ("pulls", "add", [WAITING_RELEASE]),
    "tag": ("pulls.0.title", "set", "chore: something else"),
    "edited-before": (f"{UPDATED}.1.lastEditedAt", "set", "2026-12-01T11:44:59Z"),
    "edited-at-margin": (f"{UPDATED}.1.lastEditedAt", "set", "2026-12-01T11:45:00Z"),
    "edited-after": (f"{UPDATED}.1.lastEditedAt", "set", "2026-12-01T12:20:00Z"),
    "merged-before": (f"{UPDATED}.0.mergedAt", "set", "2026-12-01T11:44:59Z"),
    "merged-at-margin": (f"{UPDATED}.0.mergedAt", "set", "2026-12-01T11:45:00Z"),
    "merged-during-read": (f"{UPDATED}.0.mergedAt", "set", "2026-12-01T11:59:59Z"),
    "merged-after": (f"{UPDATED}.0.mergedAt", "set", "2026-12-01T12:00:01Z"),
    "tip-not-listed": (f"{UPDATED}.0.mergeCommit.oid", "set", "d" * 40),
    "no-merged-at": (f"{UPDATED}.0.mergedAt", "drop", None),
    "null-merged-at": (f"{UPDATED}.0.mergedAt", "set", None),
    "bad-merged-at": (f"{UPDATED}.0.mergedAt", "set", "soon"),
    "no-merge-commit": (f"{UPDATED}.0.mergeCommit", "set", None),
    "no-merge-commit-field": (f"{UPDATED}.0.mergeCommit", "drop", None),
    "bad-merge-commit": (f"{UPDATED}.0.mergeCommit", "set", "unknown"),
    "no-merge-oid": (f"{UPDATED}.0.mergeCommit.oid", "drop", None),
    "null-other-oid": (f"{UPDATED}.1.mergeCommit.oid", "set", None),
    "bad-other-date": (f"{UPDATED}.1.mergedAt", "set", "soon"),
    "duplicate-tip-recent": (f"{UPDATED}.1.mergeCommit.oid", "set", COMMIT_A),
    "full-page-old": (UPDATED, "add", [OLD_UPDATE] * 98),
    "full-page-recent": (UPDATED, "add", [RECENT_UPDATE] * 98),
    "no-commit-date": ("commit.committedDate", "drop", None),
    "bad-commit-date": ("commit.committedDate", "set", "soon"),
    "bad-edit-date": (f"{UPDATED}.1.lastEditedAt", "set", "soon"),
    "no-edit-field": (f"{UPDATED}.1.lastEditedAt", "drop", None),
    "no-updated-list": (UPDATED, "set", None),
    "empty-edit-date": (f"{UPDATED}.1.lastEditedAt", "set", ""),
    "tip-on-other-branch": (f"{UPDATED}.0.baseRefName", "set", "release/1"),
    "no-tip-branch": (f"{UPDATED}.0.baseRefName", "drop", None),
    "old-body": ("candidate.body", "set", RELEASE_BODY.format(OLD_NOTES)),
    "part-of-body": ("candidate.body", "set", RELEASE_BODY.format(NEW_NOTES[: -len("* new")])),
    "longer-body": ("candidate.body", "set", RELEASE_BODY.format(f"{NEW_NOTES}\n* dropped")),
    "text-before-notes": ("candidate.body", "set", RELEASE_BODY.format(f"Hello\n\n{NEW_NOTES}")),
    "notes-after-end": ("candidate.body", "set", f"{RELEASE_BODY.format(OLD_NOTES)}\n{NEW_NOTES}"),
    "no-end-line": ("candidate.body", "set", f"Opened by a bot\n---\n\n{NEW_NOTES}\n"),
    "more-lines-after": ("candidate.body", "set", f"{RELEASE_BODY.format(NEW_NOTES)}\n---\nmore"),
    "null-body": ("candidate.body", "set", None),
    "old-title": ("pulls.0.title", "set", "chore(main): release 0.9.0"),
    "longer-title": ("pulls.0.title", "set", "chore(main): release 11.0.0"),
    "first-release": ("files.CHANGELOG%md", "set", f"# Changelog\n\n{NEW_NOTES}\n"),
    "no-changelog": ("files.CHANGELOG%md", "drop", None),
    "no-version": ("files.CHANGELOG%md", "set", "# Changelog\n"),
    "large-changelog": ("files.CHANGELOG%md", "set", {"content": "", "encoding": "none"}),
    "changelog-list": ("files.CHANGELOG%md", "set", []),
    "other-changelog": ("config.packages.%.changelog-path", "set", "docs/NEWS.md"),
}


def current_release_state(forge) -> dict:
    """Serve one verified release pull on the default branch tip and return its parts."""
    base, head = COMMIT_A, COMMIT_B
    commit = {
        "oid": head,
        "committedDate": "2026-12-01T12:00:00Z",
        "parents": {"nodes": [{"oid": base}]},
        "author": {"user": {"login": "train[bot]"}},
        "signature": {"isValid": True, "signer": {"login": "web-flow"}},
    }
    candidate = {
        "number": 11,
        "body": RELEASE_BODY.format(NEW_NOTES).replace("\n", "\r\n"),
        "headRefOid": head,
        "baseRefOid": base,
        "isCrossRepository": False,
        "commits": {"nodes": [{"commit": commit}]},
    }
    other = {
        "updatedAt": "2026-12-01T12:20:00Z",
        "lastEditedAt": "2026-12-01T09:00:00Z",
        "mergedAt": "2026-12-01T11:55:00Z",
        "baseRefName": "main",
        "mergeCommit": {"oid": "c" * 40},
    }
    merged = [copy.deepcopy(TIP_UPDATE), other]
    tip, nodes, updated = {"name": "main", "target": {"oid": base}}, [candidate], {"nodes": merged}
    forge.config = {"packages": {".": {"package-name": "app"}}}
    forge.files = {"CHANGELOG.md": f"# Changelog\n\n{NEW_NOTES}\n\n{OLD_NOTES}\n"}
    forge.pulls = [open_release_pull(11, (PENDING,), CURRENT_BRANCH)]
    forge.proof = {"defaultBranchRef": tip, "candidate": {"nodes": nodes}, "updated": updated}
    parts = {"tip": tip, "nodes": nodes, "candidate": candidate, "commit": commit}
    parts |= {"updated": updated, "config": forge.config, "pulls": forge.pulls}
    return parts | {"files": forge.files}


def plant_change(state: dict, place: str, action: str, value) -> None:
    """Set, extend or drop one value of the served state."""
    *path, last = (name.replace("%", ".") for name in place.split("."))
    target = state
    for name in path:
        target = target[int(name) if isinstance(target, list) else name]
    if action == "add":
        target[last].extend(copy.deepcopy(value))
    elif action == "drop":
        del target[last]
    else:
        target[last] = copy.deepcopy(value)


@pytest.mark.parametrize("change", CURRENT_RELEASE_CHANGES)
def test_current_release_reuses_only_verified_single_package(tmp_path, forge, change):
    """Preserve edits and checks when a train repeats on the same default branch tip."""
    state = current_release_state(forge)
    if CURRENT_RELEASE_CHANGES[change]:
        plant_change(state, *CURRENT_RELEASE_CHANGES[change])
    if change == "multiple":
        state["nodes"][1] = state["candidate"]
    done, outputs = settings(tmp_path, forge)
    assert done.returncode == 0, done.stdout + done.stderr
    reuse = change in {
        "current",
        "edited-before",
        "merged-before",
        "full-page-old",
        "first-release",
        "more-lines-after",
    }
    if change == "merged-pending":
        assert "frozen=false" in outputs and '"tag":"' in outputs
    else:
        assert outputs == f"skip=false\npending=[]\nfrozen={str(reuse).lower()}\n"
    assert ("already current" in done.stdout) == reuse
    unreadable = change in {"no-changelog", "changelog-list", "other-changelog"}
    assert ("is not readable" in done.stdout) == unreadable
