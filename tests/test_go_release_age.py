# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Offline unit tests for Go go.mod and go.sum release age verification."""

from __future__ import annotations

import base64
import http.client
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))
import cargo_release_age as shared
import go_release_age as age


def _h1(seed: int) -> str:
    """Build a deterministic canonical h1:<32-byte base64>= digest."""
    raw = bytes([(seed + idx) % 256 for idx in range(32)])
    return "h1:" + base64.b64encode(raw).decode("ascii")


def _sum_both(path: str, version: str, zip_seed: int, mod_seed: int) -> str:
    """Format both archive and /go.mod lines for one module version in go.sum."""
    return f"{path} {version} {_h1(zip_seed)}\n{path} {version}/go.mod {_h1(mod_seed)}\n"


def _sumdb_record(path: str, version: str, zip_seed: int, mod_seed: int) -> bytes:
    """Format a signed-style sum.golang.org/lookup response body."""
    body = (
        f"75280948\n"
        f"{path} {version} {_h1(zip_seed)}\n"
        f"{path} {version}/go.mod {_h1(mod_seed)}\n"
        f"\ngo.sum database tree\n75575901\n{_h1(99)[3:]}\n"
    )
    return body.encode("utf-8")


def _index_line(path: str, version: str, timestamp: str) -> str:
    """Format one JSON line of index.golang.org/index."""
    return json.dumps({"Path": path, "Version": version, "Timestamp": timestamp})


def _rich_control() -> tuple[bytes, bytes, bytes, bytes]:
    """Build a passing (before_mod, after_mod, before_sum, after_sum) multi-module fixture."""
    before_mod = (
        b"// Demo module\n"
        b"module example.com/demo\n\n"
        b"go 1.24.0\n"
        b"toolchain go1.24.1\n"
        b"tool example.com/cmd/linter\n\n"
        b"require github.com/BurntSushi/toml v1.3.0\n"
        b"require (\n"
        b"\texample.com/old-only v0.1.0 // indirect\n"
        b"\texample.com/local-fork v1.0.0\n"
        b")\n\n"
        b"replace example.com/local-fork => ../local-fork\n"
        b"exclude example.com/bad v0.9.0\n"
        b"retract (\n"
        b"\tv0.0.1\n"
        b")\n"
    )
    after_mod = (
        b"// Demo module\n"
        b"module example.com/demo\n\n"
        b"go 1.24.0\n"
        b"toolchain go1.24.1\n"
        b"tool example.com/cmd/linter\n\n"
        b"require (\n"
        b"\tgithub.com/BurntSushi/toml v1.4.0 // indirect\n"
        b"\texample.com/legacy v2.1.0+incompatible\n"
        b"\texample.com/pseudo v0.0.0-20261229191853-7993ba88af2d // indirect\n"
        b"\texample.com/local-fork v1.0.0\n"
        b")\n\n"
        b"replace example.com/local-fork => ../local-fork\n"
        b"exclude example.com/bad v0.9.0\n"
        b"retract (\n"
        b"\tv0.0.1\n"
        b")\n"
    )
    before_sum = (
        _sum_both("github.com/BurntSushi/toml", "v1.3.0", 1, 2)
        + _sum_both("example.com/old-only", "v0.1.0", 3, 4)
    ).encode("utf-8")
    after_sum = (
        _sum_both("github.com/BurntSushi/toml", "v1.4.0", 11, 12)
        + _sum_both("example.com/legacy", "v2.1.0+incompatible", 21, 22)
        + _sum_both("example.com/pseudo", "v0.0.0-20261229191853-7993ba88af2d", 31, 32)
        + f"example.com/ModOnly v1.0.0-RC/go.mod {_h1(42)}\n"
    ).encode("utf-8")
    return before_mod, after_mod, before_sum, after_sum


def _rich_fetch_table() -> dict[str, bytes]:
    """Build mock sum.golang.org, proxy.golang.org and index.golang.org responses."""
    index_body = "\n".join(
        [
            _index_line("github.com/BurntSushi/toml", "v1.4.0", "2026-12-28T10:00:00Z"),
            _index_line("example.com/legacy", "v2.1.0+incompatible", "2026-12-29T12:30:00Z"),
            _index_line(
                "example.com/pseudo",
                "v0.0.0-20261229191853-7993ba88af2d",
                "2026-12-29T23:18:14.690539Z",
            ),
            _index_line("example.com/ModOnly", "v1.0.0-RC", "2026-12-30T04:00:00+01:00"),
        ]
    ).encode("utf-8")
    t0 = "2026-12-28T09:55:00Z"
    return {
        "https://sum.golang.org/lookup/github.com/!burnt!sushi/toml@v1.4.0": _sumdb_record(
            "github.com/BurntSushi/toml", "v1.4.0", 11, 12
        ),
        "https://proxy.golang.org/github.com/!burnt!sushi/toml/@v/v1.4.0.info": json.dumps(
            {"Version": "v1.4.0", "Time": t0}
        ).encode("utf-8"),
        "https://sum.golang.org/lookup/example.com/legacy@v2.1.0+incompatible": _sumdb_record(
            "example.com/legacy", "v2.1.0+incompatible", 21, 22
        ),
        "https://proxy.golang.org/example.com/legacy/@v/v2.1.0+incompatible.info": json.dumps(
            {"Version": "v2.1.0+incompatible", "Time": t0}
        ).encode("utf-8"),
        "https://sum.golang.org/lookup/example.com/pseudo@v0.0.0-20261229191853-7993ba88af2d": (
            _sumdb_record("example.com/pseudo", "v0.0.0-20261229191853-7993ba88af2d", 31, 32)
        ),
        "https://proxy.golang.org/example.com/pseudo/@v/v0.0.0-20261229191853-7993ba88af2d.info": (
            json.dumps({"Version": "v0.0.0-20261229191853-7993ba88af2d", "Time": t0}).encode(
                "utf-8"
            )
        ),
        "https://sum.golang.org/lookup/example.com/!mod!only@v1.0.0-!r!c": _sumdb_record(
            "example.com/ModOnly", "v1.0.0-RC", 41, 42
        ),
        "https://proxy.golang.org/example.com/!mod!only/@v/v1.0.0-!r!c.info": json.dumps(
            {"Version": "v1.0.0-RC", "Time": t0}
        ).encode("utf-8"),
        f"https://index.golang.org/index?since={t0}&limit=2000": index_body,
    }


def test_good_update_names_every_module_and_index_date(tmp_path: Path, capsys) -> None:
    """Verify changed_modules, h1=None /go.mod-only target, case escaping and CLI summary."""
    b_mod, a_mod, b_sum, a_sum = _rich_control()
    targets = age.changed_modules(b_mod, a_mod, b_sum, a_sum)
    assert targets == [
        ("example.com/ModOnly", "v1.0.0-RC", None, _h1(42)),
        ("example.com/legacy", "v2.1.0+incompatible", _h1(21), _h1(22)),
        ("example.com/pseudo", "v0.0.0-20261229191853-7993ba88af2d", _h1(31), _h1(32)),
        ("github.com/BurntSushi/toml", "v1.4.0", _h1(11), _h1(12)),
    ]
    responses = _rich_fetch_table()
    files = [tmp_path / name for name in ("b.mod", "a.mod", "b.sum", "a.sum")]
    for path, content in zip(files, (b_mod, a_mod, b_sum, a_sum), strict=True):
        path.write_bytes(content)
    status = age.main([str(p) for p in files], fetch=lambda url, _lim: responses[url])
    captured = capsys.readouterr()
    assert status == 0
    assert captured.err == ""
    assert captured.out.splitlines() == [
        "example.com/ModOnly v1.0.0-RC published=2026-12-30T03:00:00+00:00",
        "example.com/legacy v2.1.0+incompatible published=2026-12-29T12:30:00+00:00",
        (
            "example.com/pseudo v0.0.0-20261229191853-7993ba88af2d "
            "published=2026-12-29T23:18:14.690539+00:00"
        ),
        "github.com/BurntSushi/toml v1.4.0 published=2026-12-28T10:00:00+00:00",
        "packages=4 newest=2026-12-30T03:00:00+00:00",
    ]


def test_backdated_commit_returns_index_timestamp() -> None:
    """When .info Time is old (backdated commit), published returns the fresh index Timestamp."""
    old_commit = "2020-01-01T00:00:00Z"
    real_pub = "2027-01-02T07:00:00Z"
    table = {
        "https://sum.golang.org/lookup/example.com/pkg@v1.0.0": _sumdb_record(
            "example.com/pkg", "v1.0.0", 1, 2
        ),
        "https://proxy.golang.org/example.com/pkg/@v/v1.0.0.info": json.dumps(
            {"Version": "v1.0.0", "Time": old_commit}
        ).encode("utf-8"),
        f"https://index.golang.org/index?since={old_commit}&limit=2000": _index_line(
            "example.com/pkg", "v1.0.0", real_pub
        ).encode("utf-8"),
    }
    stamp = age.published(
        "example.com/pkg", "v1.0.0", _h1(1), _h1(2), fetch=lambda url, _lim: table[url]
    )
    assert stamp == datetime(2027, 1, 2, 7, 0, 0, tzinfo=UTC)


def test_second_page_used_and_non_advancing_page_stops() -> None:
    """Advance to page 2 via last Timestamp, and stop early when a page fails to advance."""
    t0 = "2026-12-29T00:00:00Z"
    t1 = "2026-12-29T00:10:00Z"
    t2 = "2026-12-29T00:20:00Z"
    base = {
        "https://sum.golang.org/lookup/example.com/pkg@v1.0.0": _sumdb_record(
            "example.com/pkg", "v1.0.0", 1, 2
        ),
        "https://proxy.golang.org/example.com/pkg/@v/v1.0.0.info": json.dumps(
            {"Version": "v1.0.0", "Time": t0}
        ).encode("utf-8"),
        f"https://index.golang.org/index?since={t0}&limit=2000": _index_line(
            "example.com/other", "v0.1.0", t1
        ).encode("utf-8"),
        f"https://index.golang.org/index?since={t1}&limit=2000": "\n".join(
            [
                _index_line("example.com/other", "v0.1.0", t1),
                _index_line("example.com/pkg", "v1.0.0", t2),
            ]
        ).encode("utf-8"),
    }
    stamp = age.published(
        "example.com/pkg", "v1.0.0", _h1(1), _h1(2), fetch=lambda url, _lim: base[url]
    )
    assert stamp == datetime(2026, 12, 29, 0, 20, 0, tzinfo=UTC)

    stalled_calls: list[str] = []
    stalled = {
        **base,
        f"https://index.golang.org/index?since={t1}&limit=2000": _index_line(
            "example.com/other", "v0.1.0", t1
        ).encode("utf-8"),
    }

    def fetch_stalled(url: str, _lim: int) -> bytes:
        """Record URLs and return stalled second-page index output."""
        stalled_calls.append(url)
        return stalled[url]

    with pytest.raises(ValueError, match="index did not show .* within the bound"):
        age.published("example.com/pkg", "v1.0.0", _h1(1), _h1(2), fetch=fetch_stalled)
    assert len([u for u in stalled_calls if "index.golang.org" in u]) == 2


def test_version_absent_and_fifth_index_page_is_never_read() -> None:
    """Stop after at most 4 index pages and refuse without ever requesting a 5th page."""
    times = [f"2026-12-29T0{hour}:00:00Z" for hour in range(6)]
    index_pages = 0

    def fetch(url: str, _lim: int) -> bytes:
        """Serve advancing index pages and fail if a fifth page is requested."""
        nonlocal index_pages
        if url.startswith("https://sum.golang.org/lookup/"):
            return _sumdb_record("example.com/pkg", "v1.0.0", 1, 2)
        if url.endswith(".info"):
            return json.dumps({"Version": "v1.0.0", "Time": times[0]}).encode("utf-8")
        index_pages += 1
        if index_pages >= 5:
            pytest.fail("fifth index page must never be read")
        return _index_line("example.com/other", f"v0.{index_pages}.0", times[index_pages]).encode(
            "utf-8"
        )

    with pytest.raises(
        ValueError, match="index did not show example.com/pkg@v1.0.0 within the bound"
    ):
        age.published("example.com/pkg", "v1.0.0", _h1(1), _h1(2), fetch=fetch)
    assert index_pages == 4


@pytest.mark.parametrize(("zip_seed", "mod_seed"), [(99, 2), (1, 99)])
def test_planted_wrong_digest_is_refused(
    tmp_path: Path, capsys, zip_seed: int, mod_seed: int
) -> None:
    """Reject mismatches on either the module archive h1 or the /go.mod h1 in sum.golang.org."""
    t0 = "2026-12-29T00:00:00Z"
    table = {
        "https://sum.golang.org/lookup/example.com/pkg@v1.1.0": _sumdb_record(
            "example.com/pkg", "v1.1.0", zip_seed, mod_seed
        ),
        "https://proxy.golang.org/example.com/pkg/@v/v1.1.0.info": json.dumps(
            {"Version": "v1.1.0", "Time": t0}
        ).encode("utf-8"),
        f"https://index.golang.org/index?since={t0}&limit=2000": _index_line(
            "example.com/pkg", "v1.1.0", t0
        ).encode("utf-8"),
    }
    with pytest.raises(ValueError, match="digest mismatch"):
        age.published(
            "example.com/pkg", "v1.1.0", _h1(1), _h1(2), fetch=lambda url, _lim: table[url]
        )
    b_mod, a_mod, b_sum, a_sum = _simple_pair()
    files = [tmp_path / n for n in ("b.mod", "a.mod", "b.sum", "a.sum")]
    for path, content in zip(files, (b_mod, a_mod, b_sum, a_sum), strict=True):
        path.write_bytes(content)
    assert age.main([str(p) for p in files], fetch=lambda url, _lim: table[url]) == 1
    captured = capsys.readouterr()
    assert captured.out == "" and "digest mismatch" in captured.err


def test_one_unproven_module_among_proven_ones_emits_nothing_on_stdout(
    tmp_path: Path, capsys
) -> None:
    """When a later module is absent from the index, CLI exits 1 with nothing on stdout."""
    b_mod, a_mod, b_sum, a_sum = _rich_control()
    responses = _rich_fetch_table()
    t0 = "2026-12-28T09:55:00Z"
    responses[f"https://index.golang.org/index?since={t0}&limit=2000"] = "\n".join(
        [
            _index_line("example.com/ModOnly", "v1.0.0-RC", "2026-12-30T04:00:00+01:00"),
            _index_line("example.com/legacy", "v2.1.0+incompatible", "2026-12-29T12:30:00Z"),
        ]
    ).encode("utf-8")
    responses["https://index.golang.org/index?since=2026-12-29T12:30:00Z&limit=2000"] = b""
    files = [tmp_path / n for n in ("b.mod", "a.mod", "b.sum", "a.sum")]
    for path, content in zip(files, (b_mod, a_mod, b_sum, a_sum), strict=True):
        path.write_bytes(content)
    assert age.main([str(p) for p in files], fetch=lambda url, _lim: responses[url]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "within the bound" in captured.err


def _simple_pair() -> tuple[bytes, bytes, bytes, bytes]:
    """Return a minimal passing single-module update used as control for negative cases."""
    before_mod = (
        b"module example.com/app\n\n"
        b"go 1.24.0\n"
        b"require ()\n"
        b"replace ()\n"
        b"replace (\n\t// kept comment\n\texample.com/kept v1.0.0 => ../kept\n)\n"
        b"require example.com/pkg v1.0.0\n"
        b"require example.com/kept v1.0.0\n"
    )
    after_mod = (
        b"module example.com/app\n\n"
        b"go 1.24.0\n"
        b"require ()\n"
        b"replace ()\n"
        b"replace (\n\t// kept comment\n\texample.com/kept v1.0.0 => ../kept\n)\n"
        b"require example.com/pkg v1.1.0\n"
        b"require example.com/kept v1.0.0\n"
    )
    before_sum = (_sum_both("example.com/pkg", "v1.0.0", 1, 2) * 2).encode("utf-8")
    after_sum = _sum_both("example.com/pkg", "v1.1.0", 1, 2).encode("utf-8")
    return before_mod, after_mod, before_sum, after_sum


@pytest.mark.parametrize(
    ("b_mod_edit", "a_mod_edit", "b_sum_edit", "a_sum_edit"),
    [
        (
            None,
            lambda s: s.replace("module example.com/app", "module example.com/other"),
            None,
            None,
        ),
        (None, lambda s: s.replace("go 1.24.0", "go 1.24.1"), None, None),
        (None, lambda s: s + "toolchain go1.24.2\n", None, None),
        (None, lambda s: s + "tool example.com/t\n", None, None),
        (None, lambda s: s + "replace example.com/a => ../a\n", None, None),
        (None, lambda s: s + "exclude example.com/a v1.0.0\n", None, None),
        (None, lambda s: s + "retract v0.1.0\n", None, None),
        (None, lambda s: "// added comment\n" + s, None, None),
        (None, lambda s: s + "unknown_dir foo\n", None, None),
        (None, lambda s: s.replace("v1.1.0", "v1.1.0 // unexpected"), None, None),
        (None, lambda s: s + "require example.com/pkg v1.1.0\n", None, None),
        (
            None,
            lambda s: s.replace(
                "require example.com/kept v1.0.0", "require example.com/kept v1.1.0"
            ),
            None,
            lambda s: s + _sum_both("example.com/kept", "v1.1.0", 5, 6),
        ),
        (
            lambda s: s + "replace example.com/pkg => ../pkg\n",
            lambda s: s + "replace example.com/pkg => ../pkg\n",
            None,
            None,
        ),
        (None, None, None, lambda s: s.splitlines()[0] + "\n"),
        (None, None, None, lambda s: s.splitlines()[1] + "\n"),
        (None, None, None, lambda s: s + f"example.com/ziponly v1.0.0 {_h1(8)}\n"),
        (None, None, None, lambda s: s + f"example.com/pkg v1.1.0 {_h1(77)}\n"),
        (
            None,
            None,
            lambda s: s + f"example.com/pkg v1.1.0/go.mod {_h1(88)}\n",
            None,
        ),
        (None, None, None, lambda s: s.replace(" ", "\t", 1)),
        (None, None, None, lambda s: s.replace("h1:", "sha256:")),
        (None, None, None, lambda s: s + f"example.com/bad v1.0.0 h1:{'A' * 43}=\n"),
    ],
)
def test_refused_gomod_and_gosum_forms_next_to_passing_control(
    b_mod_edit, a_mod_edit, b_sum_edit, a_sum_edit
) -> None:
    """Passing control succeeds while every refused go.mod and go.sum form raises ValueError."""
    b_mod, a_mod, b_sum, a_sum = _simple_pair()
    assert age.changed_modules(b_mod, a_mod, b_sum, a_sum) == [
        ("example.com/pkg", "v1.1.0", _h1(1), _h1(2))
    ]
    bm = b_mod_edit(b_mod.decode()).encode() if b_mod_edit else b_mod
    am = a_mod_edit(a_mod.decode()).encode() if a_mod_edit else a_mod
    bs = b_sum_edit(b_sum.decode()).encode() if b_sum_edit else b_sum
    as_ = a_sum_edit(a_sum.decode()).encode() if a_sum_edit else a_sum
    with pytest.raises(ValueError):
        age.changed_modules(bm, am, bs, as_)


def test_target_bounds_zero_sixty_four_and_sixty_five() -> None:
    """Refuse 0 and 65 targets while accepting the exact boundary of 64 targets."""
    b_mod, _, b_sum, _ = _simple_pair()
    with pytest.raises(ValueError, match="number of changed"):
        age.changed_modules(b_mod, b_mod, b_sum, b_sum)

    mod_base = b"module example.com/m\n\ngo 1.24.0\n"
    sum_64 = "".join(f"example.com/p{i} v1.0.0/go.mod {_h1(i)}\n" for i in range(64)).encode()
    assert len(age.changed_modules(mod_base, mod_base, b"", sum_64)) == 64

    sum_65 = sum_64 + f"example.com/p64 v1.0.0/go.mod {_h1(64)}\n".encode()
    with pytest.raises(ValueError, match="number of changed"):
        age.changed_modules(mod_base, mod_base, b"", sum_65)


@pytest.mark.parametrize(
    "bad_mod",
    [
        b"",
        b"\xff\xfe",
        b"module example.com/a\r\ngo 1.24.0\r\n",
        b"module a b\n",
        b"module example.com/a\nmodule example.com/b\n",
        b"module example.com/a\nrequire (\n\texample.com/x v1.0.0\n",
        b"module example.com/a\nrequire (\n\tbad-line\n)\n",
        b"module example.com/a\nrequire (example.com/x v1.0.0)\n",
        b"module example.com/a\nreplace example.com/x\n",
        b"module example.com/a\nreplace a b c => ../x\n",
        b"module example.com/a\ntool (\n\texample.com/t\n",
    ],
)
def test_malformed_gomod_inputs_refused(bad_mod: bytes) -> None:
    """Reject malformed, incomplete, CR-terminated and invalid-UTF-8 go.mod files."""
    _, a_mod, b_sum, a_sum = _simple_pair()
    with pytest.raises(ValueError):
        age.changed_modules(bad_mod, a_mod, b_sum, a_sum)


@pytest.mark.parametrize(
    ("info_body", "index_body", "sumdb_body"),
    [
        (b'{"Version":"v1.0.0"}', b"", None),
        (b'{"Version":"v1.0.0","Time":"2026-12-29T00:00:00"}', b"", None),
        (b'{"Version":"v1.0.0","Time":"2026-W01-1T00:00:00Z"}', b"", None),
        (b'{"Version":"v1.0.1","Time":"2026-12-29T00:00:00Z"}', b"", None),
        (b'{"Version":"v1.0.0","Version":"v1.0.0","Time":"2026-12-29T00:00:00Z"}', b"", None),
        (
            b'{"Version":"v1.0.0","Time":"2026-12-29T01:00:00Z"}',
            b'{"Path":"example.com/pkg","Version":"v1.0.0"}',
            None,
        ),
        (
            b'{"Version":"v1.0.0","Time":"2026-12-29T01:00:00Z"}',
            b'{"Path":"example.com/pkg","Version":"v1.0.0","Timestamp":"2026-12-29T01:00:00"}',
            None,
        ),
        (
            b'{"Version":"v1.0.0","Time":"2026-12-29T01:00:00Z"}',
            b'{"Path":"example.com/pkg","Version":"v1.0.0","Timestamp":"2026-12-29T00:59:59Z"}',
            None,
        ),
        (
            b'{"Version":"v1.0.0","Time":"2026-12-29T01:00:00Z"}',
            b"[]",
            None,
        ),
        (
            b'{"Version":"v1.0.0","Time":"2026-12-29T01:00:00Z"}',
            (
                b'{"Path":"example.com/other","Version":"v0.1.0",'
                b'"Timestamp":"2026-12-29T01:00:00Z"}\n'
            )
            * 2001,
            None,
        ),
        (b'{"Version":"v1.0.0","Time":"2026-12-29T01:00:00Z"}', b"", b"bad\n"),
        (
            b'{"Version":"v1.0.0","Time":"2026-12-29T01:00:00Z"}',
            b"",
            f"1\nexample.com/other v1.0.0/go.mod {_h1(2)}\n".encode(),
        ),
    ],
)
def test_published_refuses_bad_sumdb_info_and_index_records(
    info_body: bytes, index_body: bytes, sumdb_body: bytes | None
) -> None:
    """Refuse missing or naive timestamps, pre-Time index rows, duplicate keys and bad sumdb."""
    sumdb = sumdb_body or _sumdb_record("example.com/pkg", "v1.0.0", 1, 2)

    def fetch(url: str, _lim: int) -> bytes:
        """Dispatch mock sumdb, .info and index payloads by URL."""
        if url.startswith("https://sum.golang.org/lookup/"):
            return sumdb
        if url.endswith(".info"):
            return info_body
        return index_body

    with pytest.raises(ValueError):
        age.published("example.com/pkg", "v1.0.0", _h1(1), _h1(2), fetch=fetch)


@pytest.mark.parametrize(
    ("path", "version", "h1", "h1mod"),
    [
        ("", "v1.0.0", _h1(1), _h1(2)),
        (".", "v1.0.0", _h1(1), _h1(2)),
        ("..", "v1.0.0", _h1(1), _h1(2)),
        ("example.com/../evil", "v1.0.0", _h1(1), _h1(2)),
        ("example.com/./evil", "v1.0.0", _h1(1), _h1(2)),
        ("example.com//evil", "v1.0.0", _h1(1), _h1(2)),
        ("/example.com/pkg", "v1.0.0", _h1(1), _h1(2)),
        ("example.com/pkg$bad", "v1.0.0", _h1(1), _h1(2)),
        ("example.com/pkg", "1.0.0", _h1(1), _h1(2)),
        ("example.com/pkg", "v01.0.0", _h1(1), _h1(2)),
        ("example.com/pkg", "v1.0.0+other", _h1(1), _h1(2)),
        ("example.com/pkg", "v1.0.0", "bad", _h1(2)),
        ("example.com/pkg", "v1.0.0", _h1(1), None),
    ],
)
def test_published_validates_inputs_before_building_url(
    path: str, version: str, h1: str | None, h1mod: str | None
) -> None:
    """Reject invalid module paths, versions and digests before calling fetch."""
    with pytest.raises(ValueError):
        age.published(
            path,
            version,
            h1,
            h1mod,
            fetch=lambda *_: pytest.fail("unexpected registry fetch"),
        )


def test_oversize_line_limits_and_cli_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    """Reject oversized bytes, excessive line counts and transport exceptions cleanly."""
    _, a_mod, b_sum, a_sum = _simple_pair()
    with pytest.raises(ValueError, match="byte limit"):
        age.changed_modules(b"a" * (age.MAX_MOD_BYTES + 1), a_mod, b_sum, a_sum)
    with pytest.raises(ValueError, match="line limit"):
        age.changed_modules(b"module m\n" + b"\n" * age.MAX_LINES, a_mod, b_sum, a_sum)

    files = [tmp_path / n for n in ("b.mod", "a.mod", "b.sum", "a.sum")]
    b_mod, a_mod, b_sum, a_sum = _simple_pair()
    for path, content in zip(files, (b_mod, a_mod, b_sum, a_sum), strict=True):
        path.write_bytes(content)
    for exc in (
        OSError("io fail"),
        http.client.RemoteDisconnected("closed"),
        KeyError("k"),
        TypeError("t"),
    ):
        assert (
            age.main([str(p) for p in files], fetch=lambda *_a, _e=exc: (_ for _ in ()).throw(_e))
            == 1
        )
        captured = capsys.readouterr()
        assert captured.out == "" and captured.err != ""

    monkeypatch.setattr(shared, "ALLOWED_REGISTRIES", ("https://only.example/",))
    with pytest.raises(ValueError, match="unsupported registry"):
        shared.registry_bytes("https://proxy.golang.org/example.com/m/@v/v1.0.0.info", 64)


def test_only_a_line_feed_ends_a_line() -> None:
    """Go ends a line at a line feed, so a Unicode separator must not start a new one."""
    before_mod, after_mod, before_sum, after_sum = _rich_control()
    assert age.changed_modules(before_mod, after_mod, before_sum, after_sum)
    hidden = after_mod.replace(
        b"v1.4.0 // indirect\n", "v1.4.0 // indirect\u2028example.com/x v1.0.0\n".encode()
    )
    assert hidden != after_mod
    with pytest.raises(ValueError, match="unsupported line in require block"):
        age.changed_modules(before_mod, hidden, before_sum, after_sum)


def test_unchanged_ignore_directives_are_accepted() -> None:
    """An ignore directive may stand in both files, and a changed one is refused."""
    before_mod, after_mod, before_sum, after_sum = _rich_control()
    extra = b"ignore ./static\nignore (\n\t./assets\n)\n"
    assert age.changed_modules(before_mod + extra, after_mod + extra, before_sum, after_sum)
    with pytest.raises(ValueError, match="non-require"):
        age.changed_modules(before_mod, after_mod + extra, before_sum, after_sum)
