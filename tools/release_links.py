#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Judge the forge addresses in release notes before release-please publishes them.

release-please builds a release from the description of the merged release pull
request that still carries `autorelease: pending`. The forge renders that
description, so an address counts when a reader can follow it (decision record 0159).

    release_links.py check

Environment: TOKEN, REPO, and optionally GITHUB_API_URL, GITHUB_GRAPHQL_URL and
GITHUB_SERVER_URL. Exit codes: 0 pass, 1 refused or not read, 2 usage.
"""

import http.client
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from release_labels import (
    PENDING_LABEL,
    TIMEOUT,
    AllowedRedirect,
    CallError,
    call,
    read_default_branch,
)

MAX_LOOKUPS = 100
MAX_SECONDS = 240
MAX_REFERENCE_PARTS = 5
# The signs that stay as they are in the path of an address, beside letters and digits.
URL_SIGNS = "/%:@!$&'()*+,;="
SHOWN = 200
# A workflow file with its reference, as a signature names it; it is no page.
SIGNER = re.compile(r"/*[^/]+/[^/]+/\.github/workflows/[^/@]+@.+")
# The long spelling of a reference; the forge serves files and ranges under both spellings.
LONG_NAME = re.compile(r"refs/(?:heads|tags)/")
# Names that git also looks up as a folder of references, where a file page does not.
REF_FOLDER = re.compile(r"(?:refs|heads|tags|pull|remotes)/")
# The query with which a file page answers with the file itself.
RAW_VIEW = re.compile(r"[^?#]*\?(?:[^#]*&)?raw=")
# The host that serves the files of github.com itself; images in notes often name it.
RAW_HOST = "raw.githubusercontent.com"
# Renovate writes this host for addresses of github.com; it leads to the same path there.
REDIRECT_HOST = "redirect.github.com"
# First path segments that are pages of the forge, not owners: the names of
# github-reserved-names 2.2.0 (MIT) that no account holds, and pages seen on the forge.
FORGE_PAGES = re.compile(
    r"""
    about| accelerator| account| admin| advisories| anonymous| any| api| apps| attributes|
    auth| billing| blob| blog| bounty| branches| business| businesses| c| cache|
    case-studies| categories| central| certification| changelog| chat| cla| cloud|
    codereview| codespaces| collection| collections| comments| commit| commits| companies|
    compare| contact| contributing| cookbook| copilot| coupons| customer| customer-stories|
    customer-terms| customers| dashboard| dashboards| design| develop| developer| diff|
    discover| discussions| downloads| downtime| editor| editors| edu| education| enterprise|
    enterprises| events| explore| featured| features| feed| files| fixtures| forked| garage|
    gist| gists| git-guides| github-copilot| graphs| groups| guide| guides| help|
    help-wanted| home| hooks| hosting| hovercards| identicons| identity| images| individual|
    info| integration| interfaces| introduction| invalid-email-address| investors| issues|
    jobs| join| journal| journals| lab| labs| languages| launch| layouts| learn| legal|
    library| linux| listings| lists| login| logos| logout| mac| maintenance| malware| man|
    marketplace| mcp| mention| mentioned| mentioning| mentions| migrating| milestones| mine|
    mirrors| mobile| navigation| network| new| news| newsletter| newsroom| none| nonprofit|
    nonprofits| notices| notifications| oauth| offer| open-source| organisations|
    organizations| orgs| pages| partners| password_reset| payments| personal| plans| plugins|
    popular| popularity| posts| premium-support| press| preview| pricing| professional|
    projects| pulls| raw| readme| recommendations| redeem| releases| render| reply| repos|
    repositories| resources| restore| revert| save-net-neutrality| saved| scraping| search|
    security| security-advisories| services| session| sessions| settings| shareholders|
    showcases| signin| signup| site| site-policy| sitemap| social-impact| socials| solutions|
    spam| spark| sponsors| ssh| staff| starred| stars| static| status| statuses| storage|
    store| stories| styleguide| subscriptions| suggest| suggestion| suggestions| support|
    talks| teach| teacher| teachers| teaching| team| teams| ten| terms| timeline| topic|
    topics| tos| tour| train| training| translations| tree| trending| trust-center|
    undefined| user-attachments| username| users| visualization| w| why-github| wiki| wikis|
    windows| works-with| www0| www1| www2| www3| www4| www5| www6| www7| www8| www9
    """,
    re.IGNORECASE | re.VERBOSE,
)
# Pictures that a repository serves beside its files: badges, attachments and its wiki.
SERVED_IMAGES = re.compile(
    r"(?:actions/)?workflows/.+/badge\.svg|releases/(?:latest/)?download/.+|(?:assets|files|wiki)/.+"
)
# What a repository address can name besides files and ranges. Only the repository is judged.
PLACED = re.compile(
    rf"|compare/.+|commit/[0-9a-f]{{7,64}}|(?:pull|issues|discussions|milestone)/\d+(?:/.+)?|"
    rf"issues|pulls|commits|tags|branches|discussions|milestones|wiki|actions|"
    rf"releases(?:/latest|/tag/.+)?|{SERVED_IMAGES.pattern}"
)
# The verdict on an address in no known form: neither dead nor found.
NOT_CHECKED = "not checked"


class Gone(str):
    """A verdict of the forge API that the page itself can refute by opening."""

    __slots__ = ()


# The start of an address that names a host; browsers take any number of slashes, except
# behind the scheme of the page itself (see `locate`).
HOST_START = re.compile(r"(?:https?:/*|//+)", re.IGNORECASE)
# Characters a browser drops at both ends of an address: controls and the plain space.
ENDS = "".join(map(chr, range(0x21)))
# Every character that the host mapping of browsers (Unicode UTS 46) leaves out.
DROPPED = {
    code: None
    for first, last in (
        (0xAD, 0xAD),
        (0x34F, 0x34F),
        (0x115F, 0x1160),
        (0x17B4, 0x17B5),
        (0x180B, 0x180F),
        (0x200B, 0x200B),
        (0x2060, 0x2064),
        (0x206A, 0x206F),
        (0x3164, 0x3164),
        (0xFE00, 0xFE0F),
        (0xFEFF, 0xFEFF),
        (0xFFA0, 0xFFA0),
        (0x1BCA0, 0x1BCA3),
        (0x1D173, 0x1D17A),
        (0xE0100, 0xE01EF),
    )
    for code in range(first, last + 1)
}
# Half of a character that JSON can carry and no address can: it cannot be written as UTF-8.
HALF_CHARACTER = re.compile("[\ud800-\udfff]")
# One picture of a `srcset`: the address runs to white space, its size to the next comma.
SOURCE = re.compile(r"([^\s,]\S*)(?:(?<=,)|[^,]*)")
PULLS_QUERY = """
query($owner: String!, $name: String!, $label: String!) {
  repository(owner: $owner, name: $name) {
    pullRequests(states: [OPEN, MERGED], labels: [$label], first: 100) {
      pageInfo { hasNextPage }
      nodes { number state baseRefName bodyHTML }
    }
  }
}
"""
FILE_QUERY = """
query($owner: String!, $name: String!, $expression: String!) {
  repository(owner: $owner, name: $name) { object(expression: $expression) { __typename } }
}
"""


def page_opens(url, shown):
    """Whether the address opens for anyone: no token is sent, and a login page is no answer.

    The end of the redirects has to lie on the host asked or on the one for files. What is
    shown as a picture has to be a file, and the forge answers with a page where it has none.
    """
    opener = urllib.request.build_opener(AllowedRedirect)
    try:
        with opener.open(url, timeout=TIMEOUT) as answer:
            end, page = urllib.parse.urlsplit(answer.url), answer.headers.get_content_type()
    except urllib.error.HTTPError as err:
        err.close()
        return False
    except (CallError, OSError, http.client.HTTPException, ValueError):
        return False
    if end.netloc not in (urllib.parse.urlsplit(url).netloc, RAW_HOST):
        return False
    return end.path.strip("/").partition("/")[0] != "login" and not (shown and page == "text/html")


def graphql(url, token, query, variables):
    """The repository part of one GraphQL read; an error or an odd shape is a call error."""
    body = {"query": query, "variables": variables}
    answer = call(url, token, method="POST", body=body, read_only=True)[1]
    if not isinstance(answer, dict) or answer.get("errors"):
        raise CallError(f"GraphQL read failed: {str(answer)[:SHOWN]}")
    data = answer.get("data")
    found = data.get("repository") if isinstance(data, dict) else None
    if not isinstance(found, dict):
        raise CallError("GraphQL read failed: no repository in the answer")
    return found


@dataclass
class Forge:
    """The forge as the notes name it: a look-up is kept, asked once, and counts for the bounds."""

    api_url: str
    graphql_url: str
    token: str
    repo: str
    server: str = "https://github.com"
    started: float = field(default_factory=time.monotonic)
    known: dict = field(default_factory=dict)

    def _once(self, key, fetch):
        """The kept answer or failure for the key, or a new one while the bounds allow it."""
        if key not in self.known:
            if len(self.known) >= MAX_LOOKUPS:
                raise CallError(f"more than {MAX_LOOKUPS} addresses to look up")
            if time.monotonic() - self.started > MAX_SECONDS:
                raise CallError(f"look-ups took more than {MAX_SECONDS} seconds")
            try:
                self.known[key] = fetch()
            except CallError as err:
                self.known[key] = err
        kept = self.known[key]
        if isinstance(kept, CallError):
            raise kept
        return kept

    def read(self, path):
        """The answer for an API path, or None when the forge does not know it."""
        return self._once(path, lambda: self._get(path))

    def _get(self, path):
        """One read; only a plain 404 means that there is nothing, a `null` answer does not."""
        try:
            answer = call(f"{self.api_url}{path}", self.token)[1]
        except CallError as err:
            if err.status == 404:
                return None
            raise
        if answer is None:
            raise CallError(f"{path[:SHOWN]}: the answer is null")
        return answer

    def entry_kind(self, repo, expression):
        """What `<reference>` or `<reference>:<path>` names, such as `Blob`, or None."""
        owner, name = repo.split("/")
        variables = {"owner": owner, "name": name, "expression": expression}
        found = self._once(
            (repo, expression),
            lambda: graphql(self.graphql_url, self.token, FILE_QUERY, variables),
        )
        if "object" not in found:
            raise CallError(f"{repo}: no object in the answer")
        entry = found["object"]
        if entry is None:
            return None
        if not isinstance(entry, dict) or not isinstance(entry.get("__typename"), str):
            raise CallError(f"{repo}: the object in the answer has no type")
        return entry["__typename"]

    def opens(self, host, path, shown):
        """Whether the page itself opens; a look-up beyond the bounds does not refute anything."""
        base = f"https://{RAW_HOST}" if host == RAW_HOST else self.server
        url = f"{base}/{urllib.parse.quote(path, safe=URL_SIGNS)}"
        try:
            return self._once((url, shown), lambda: page_opens(url, shown))
        except CallError:
            return False

    def has_tag(self, repo, tag):
        """Whether the repository has the tag; only an answer that names it counts."""
        if not can_be_tag(tag):
            return False
        found = self.read(f"/repos/{repo}/git/ref/tags/{urllib.parse.quote(tag, safe='/')}")
        if found is None:
            return False
        if not isinstance(found, dict) or found.get("ref") != f"refs/tags/{tag}":
            raise CallError(f"{repo}: the answer does not name the tag {tag[:SHOWN]}")
        return True


def say(kind, text):
    """Write one workflow command; the text cannot end it or start another."""
    escapes = {"%": "%25", "\r": "%0D", "\n": "%0A"}
    line = "".join(escapes.get(c, c if c.isprintable() else "?") for c in text)
    sys.stdout.write(f"::{kind} title=Release notes::{line}\n")


def can_be_tag(text):
    """Whether the text, as a tag name, keeps a look-up inside the tag folder.

    It refuses a colon, `..` and an empty or `.` part. Git itself refuses more names than that.
    """
    parts = text.split("/")
    return ":" not in text and ".." not in text and "" not in parts and "." not in parts


class Links(HTMLParser):
    """Every address in rendered HTML, with whether it has to be a file because it is shown."""

    def __init__(self):
        super().__init__()
        self.found = {}

    def handle_starttag(self, tag, attrs):
        """Keep the addresses of one element."""
        del tag
        for name, value in attrs:
            if name == "srcset":
                sources = [source.rstrip(",") for source in SOURCE.findall(value or "")]
            else:
                sources = [value] if value else []
            if name in ("href", "src", "srcset", "data-canonical-src"):
                self.found.update(dict.fromkeys((item, name != "href") for item in sources))


def host_name(host):
    """The host in one spelling: no user, port, `www.` or end dot, and look-alikes folded.

    A browser maps wide letters and other full stops and drops the characters in `DROPPED`, so
    they are folded or left out here as well. Any other character stays and names another host.
    """
    host = urllib.parse.unquote(host).rpartition("@")[2]
    host = unicodedata.normalize("NFKC", re.sub(r":\d*$", "", host)).casefold()
    host = host.translate(DROPPED).replace("\u3002", ".")
    return host.rstrip(".").removeprefix("www.")


def locate(address, server):
    """Host and path the address leads to on a page of the server, or None for another kind.

    Behind the scheme of the page itself, fewer than two slashes name no host: a browser reads
    `https:/owner/name` on an https page as `/owner/name`.
    """
    text = re.sub(r"[\t\r\n]", "", address).strip(ENDS)
    text = re.split(r"[?#]", text, maxsplit=1)[0].replace("\\", "/")
    scheme = server.partition("//")[0]
    if re.match(rf"{re.escape(scheme)}(?!//)", text, re.IGNORECASE):
        text = text[len(scheme) :]
        return (host_name(server.partition("//")[2]), text[1:]) if text.startswith("/") else None
    start = HOST_START.match(text)
    if start:
        host, _, path = text[start.end() :].partition("/")
        return host_name(host), path
    return (host_name(server.partition("//")[2]), text[1:]) if text.startswith("/") else None


def file_itself(kind):
    """The address up to its kind, with `raw` for a file page; `%62lob` is `blob` as well."""
    start, name = kind.groups()
    return f"{start}{'raw' if urllib.parse.unquote(name) == 'blob' else name}"


def addresses(rendered, server):
    """The forge addresses in the rendered text, in order: address, host, path, shown."""
    host = host_name(server.partition("//")[2])
    hosts = {host: host}
    if host == "github.com":
        hosts |= {RAW_HOST: RAW_HOST, REDIRECT_HOST: host}
    links = Links()
    links.feed(rendered)
    links.close()
    found = []
    for address, shown in links.found:
        place = locate(address, server)
        if place and place[0] in hosts:
            at, path = hosts[place[0]], place[1]
            if shown and at != RAW_HOST and RAW_VIEW.match(address):
                path = re.sub(r"^((?:/*[^/]+){2}/+)([^/]+)", file_itself, path)
            found.append((address, at, path, shown))
    return found


def page_verdict(host, path):
    """The verdict on an address of no repository: known pages and accounts pass."""
    path = path.strip("/")
    first = path.partition("/")[0]
    if not path or SIGNER.fullmatch(urllib.parse.unquote(path)):
        return None
    if host == RAW_HOST:
        return None if first == "wiki" else NOT_CHECKED
    known = FORGE_PAGES.fullmatch(first) or re.fullmatch(r"[\w-]+", path, re.ASCII)
    return None if known else NOT_CHECKED


def split_path(host, path):
    """Owner, repository and the raw rest of a repository path, or None for another page.

    The forge takes `.git` behind the name of a repository only when nothing follows. It reads
    repeated slashes as one, and an encoded kind such as `%72aw` as the plain one.
    """
    if SIGNER.fullmatch(urllib.parse.unquote(path)):
        return None
    segments = re.split(r"/+", path.strip("/"), maxsplit=3)
    if len(segments) < 2 or FORGE_PAGES.fullmatch(segments[0]):
        return None
    owner, name = (urllib.parse.unquote(segment) for segment in segments[:2])
    rest = segments[2:]
    if host == RAW_HOST:
        rest = ["raw", *rest]
    elif rest:
        rest[0] = urllib.parse.unquote(rest[0])
    return owner, name if rest else name.removesuffix(".git"), "/".join(rest)


def compare_problem(forge, repo, rest):
    """Why a compare address is dead, or None. The head tag does not exist before the release.

    The base is a tag, or a branch or commit that the repository has. A base with a colon names
    another repository and is not checked. Neither is an address without dots: it is the page
    on which a reader chooses a range.
    """
    base, dots, head = urllib.parse.unquote(rest).partition("..")
    if not rest.startswith("compare/"):
        return None
    if not dots:
        return NOT_CHECKED
    named = base.removeprefix("compare/")
    base = named.removeprefix("refs/tags/")
    if not base or not head.strip("."):
        return Gone("the compare address names no range")
    if ":" in base:
        return NOT_CHECKED
    if forge.has_tag(repo, base) or forge.entry_kind(repo, named) in ("Commit", "Tag"):
        return None
    return Gone(f"{repo} has no compare base {base[:SHOWN]}")


def coming_tags(found, repo):
    """The tags this release makes: the far ends of the compare addresses of the repository."""
    splits = (split_path(host, path) for _, host, path, _ in found)
    own = (rest for *names, rest in filter(None, splits) if "/".join(names).lower() == repo.lower())
    ranges = (urllib.parse.unquote(rest) for rest in own if rest.startswith("compare/"))
    heads = (ends.partition("..")[2].lstrip(".") for ends in ranges)
    return set(filter(can_be_tag, (head.removeprefix("refs/tags/") for head in heads)))


def coming_file(forge, repo, target, coming):
    """What the address names at a tag this release makes, read where the default branch is."""
    target = target.removeprefix("refs/tags/")
    for tag in sorted(coming) if repo.lower() == forge.repo.lower() else ():
        if f"{target}/".startswith(f"{tag}/") and not forge.has_tag(repo, tag):
            kind = forge.entry_kind(repo, f"HEAD:{target.removeprefix(tag).strip('/')}")
            if kind is not None:
                return kind
    return None


def full_name(host, target):
    """The target with the long spelling where git would find more than a file page serves.

    A file page reads `heads/x` as a branch of that name; the host for files reads branch `x`.
    """
    if LONG_NAME.match(target) or not REF_FOLDER.match(target):
        return target
    if host == RAW_HOST and target.startswith(("heads/", "tags/")):
        return f"refs/{target}"
    return f"refs/heads/{target}"


def entries(forge, repo, segments, cuts, coming):
    """What the segments name for each length of the reference, and then at a coming tag."""
    long = LONG_NAME.match("/".join(segments))
    first = 3 if long else 1
    for cut in range(first, min(cuts, MAX_REFERENCE_PARTS + first)):
        # A name holds no colon; git would read one as the start of a path or of a search.
        if ":" not in "".join(segments[:cut]):
            yield forge.entry_kind(repo, f"{'/'.join(segments[:cut])}:{'/'.join(segments[cut:])}")
    yield coming_file(forge, repo, "/".join(segments), coming)


def file_problem(forge, repo, place, shown, coming):
    """Why a file or image address is dead, or None. A reference may hold slashes.

    A `tree` page may name a reference alone, so there all segments can be the reference.
    One segment is a reference, never a file, and it is not looked up. A `blob` or `tree`
    page is a page, so it cannot be shown as an image.
    """
    host, rest = place
    kind, _, target = rest.partition("/")
    if shown and kind != "raw":
        served = SERVED_IMAGES.fullmatch(urllib.parse.unquote(rest))
        return None if served else Gone(f"{rest[:SHOWN] or repo} is no image")
    if kind not in ("blob", "raw", "tree"):
        return None if PLACED.fullmatch(rest) else NOT_CHECKED
    target = "/".join(part for part in urllib.parse.unquote(target).split("/") if part)
    segments = full_name(host, target).split("/")
    if len(LONG_NAME.sub("", "/".join(segments), count=1).split("/")) < 2:
        return Gone(f"{rest[:SHOWN]} names no file") if kind == "raw" else NOT_CHECKED
    cuts = len(segments) + (kind == "tree")
    # A folder has a page of its own, but nothing to show or download.
    page = kind != "raw"
    if any(
        found == "Blob" or (found and page)
        for found in entries(forge, repo, segments, cuts, coming)
    ):
        return None
    return Gone(f"{repo} has no file {target[:SHOWN]}")


def problem(forge, host, path, shown, coming):
    """Why the address is dead or old, NOT_CHECKED when its form is not known, or None."""
    if {".", ".."} & set(urllib.parse.unquote(path).split("/")):
        return "the address holds a relative step"
    split = split_path(host, path)
    if split is None:
        return page_verdict(host, path)
    owner, name, rest = split
    if not re.fullmatch(r"[\w-]+", owner, re.ASCII) or not re.fullmatch(r"[\w.-]+", name, re.ASCII):
        return Gone("the address names no repository")
    if rest and name.endswith(".git"):
        return "the forge serves nothing behind .git"
    found = forge.read(f"/repos/{owner}/{name}")
    if found is None:
        return Gone(f"the forge knows no repository {owner}/{name}")
    present = found.get("full_name") if isinstance(found, dict) else None
    if not isinstance(present, str) or not present:
        raise CallError(f"repository {owner}/{name}: no full_name in the answer")
    if present.lower() != f"{owner}/{name}".lower():
        return f"{owner}/{name} is now {present}"
    dead_range = compare_problem(forge, present, rest)
    return dead_range or file_problem(forge, present, (host, rest), shown, coming)


def well_formed(pull):
    """Whether a listed pull request holds every field the check needs."""
    return (
        isinstance(pull, dict)
        and isinstance(pull.get("number"), int)
        and not isinstance(pull["number"], bool)
        and pull.get("state") in ("OPEN", "MERGED")
        and all(isinstance(pull.get(key), str) for key in ("baseRefName", "bodyHTML"))
        and not HALF_CHARACTER.search(pull["bodyHTML"])
    )


def read_release_pulls(forge, repo):
    """Open and merged pull requests of the default branch still labelled pending.

    release-please finds the pull requests to release by that label, whatever their branch name.
    """
    owner, _, name = repo.partition("/")
    base = read_default_branch(forge.api_url, repo, forge.token)
    variables = {"owner": owner, "name": name, "label": PENDING_LABEL}
    found = graphql(forge.graphql_url, forge.token, PULLS_QUERY, variables).get("pullRequests")
    page = found.get("pageInfo") if isinstance(found, dict) else None
    more = page.get("hasNextPage") if isinstance(page, dict) else None
    if more is True:
        raise CallError(f"more than 100 pull requests carry {PENDING_LABEL}")
    pulls = found.get("nodes") if more is False else None
    if not isinstance(pulls, list) or not all(well_formed(pull) for pull in pulls):
        raise CallError("release pull requests not read: malformed answer")
    return [pull for pull in pulls if pull["baseRefName"] == base]


def judge(forge, pull, server):
    """Report every dead or unchecked address; the count of dead ones and of all seen."""
    number = pull["number"]
    kind = "error" if pull["state"] == "MERGED" else "warning"
    found, refused = addresses(pull["bodyHTML"], server), 0
    coming = coming_tags(found, forge.repo)
    for address, host, path, shown in found:
        why = problem(forge, host, path, shown, coming)
        if isinstance(why, Gone) and forge.opens(host, path, shown):
            continue
        if why == NOT_CHECKED:
            say("notice", f"#{number}: {address[:SHOWN]}: {why}")
        elif why:
            refused += 1
            say(
                kind,
                f"#{number}: {address[:SHOWN]}: {why}. Edit the description of pull "
                f"request #{number} and run this job again.",
            )
    return refused, len(found)


def check(env):
    """Judge all pending release notes; a finding in the notes of an open one only warns."""
    api_url = (env.get("GITHUB_API_URL") or "https://api.github.com").rstrip("/")
    server = (env.get("GITHUB_SERVER_URL") or "https://github.com").rstrip("/")
    graphql_url = env.get("GITHUB_GRAPHQL_URL") or f"{api_url}/graphql"
    forge = Forge(api_url, graphql_url, env["TOKEN"], env["REPO"], server)
    failed, seen = False, 0
    try:
        pulls = read_release_pulls(forge, env["REPO"])
    except CallError as err:
        say("error", str(err))
        return 1
    # Merged first: an open pull request never uses up the bounds of one that is published.
    for pull in sorted(pulls, key=lambda item: item["state"] == "OPEN"):
        merged = pull["state"] != "OPEN"
        try:
            refused, count = judge(forge, pull, server)
        except CallError as err:
            say("error" if merged else "warning", f"#{pull['number']}: not judged: {err}")
            failed = failed or merged
            continue
        seen += count
        failed = failed or (merged and refused > 0)
    if not failed:
        sys.stdout.write(f"release notes: {len(pulls)} pull requests, {seen} addresses read\n")
    return int(failed)


def main(argv, env):
    """Run the one command."""
    if argv[1:] != ["check"]:
        sys.stderr.write("usage: release_links.py check\n")
        return 2
    return check(env)


if __name__ == "__main__":
    sys.exit(main(sys.argv, os.environ))
