# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""The build script of the site: inputs, outputs, limits and exit codes."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
from conftest import ROOT

DOCUMENTS = (
    "docs/index.md",
    "docs/workflows.md",
    "docs/adr/README.md",
    "docs/releases/0.1.0.md",
    "docs/assets/x.svg",
)


@pytest.fixture
def builder(tmp_path: Path) -> Path:
    """A stand-in builder checks arguments and emits only the required home artifact."""
    root = tmp_path
    for name in DOCUMENTS:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("fixture\n", encoding="utf-8")
    (root / "Makefile").write_text("# Source\n", encoding="utf-8")
    (root / "mkdocs.yml").write_text("site_name: fixture\n", encoding="utf-8")
    (root / "tools").mkdir()
    (root / "tools/docs_site.py").write_text("# fixture\n", encoding="utf-8")
    (root / "tools/site_check.py").write_text("# fixture\n", encoding="utf-8")
    binary = root / ".venv/bin"
    binary.mkdir(parents=True)
    python = binary / "python"
    python.write_text(
        "#!/bin/sh\n"
        'case "$1" in\n'
        '*/tools/site_check.py) printf "%s" "$2" >"${1%/tools/*}/checked-path"\n'
        '  [ ! -e "${1%/tools/*}/bad-site" ] ;;\n'
        "*) printf '0+fixture\\n' ;;\n"
        "esac\n",
        encoding="utf-8",
    )
    python.chmod(0o755)
    mkdocs = binary / "mkdocs"
    mkdocs.write_text(
        f"#!{sys.executable}\n"
        "import sys\n"
        "from pathlib import Path\n"
        "assert sys.argv[1:3] == ['build', '--strict'], sys.argv\n"
        "assert sys.argv[3] == '--config-file', sys.argv\n"
        "assert sys.argv[5] == '--site-dir', sys.argv\n"
        "root = Path(sys.argv[4]).parent\n"
        "output = Path(sys.argv[6])\n"
        "(root / 'build-path').write_text(str(output))\n"
        "output.mkdir(parents=True, exist_ok=True)\n"
        "if not (root / 'no-index').exists():\n"
        "    (output / 'index.html').write_text('<h1>Fixture</h1>')\n"
        "sys.exit(3 if (root / 'fail').exists() else 0)\n",
        encoding="utf-8",
    )
    mkdocs.chmod(0o755)
    return root


def build_fixture(root: Path, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Exercise the real wrapper with a bounded stand-in build, outside the checkout."""
    return subprocess.run(
        ["bash", str(ROOT / "scripts/ci/mkdocs-build.sh"), "--root", str(root), *arguments],
        cwd=root.parent,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def test_wrapper_temporary_output_cleaned(builder: Path) -> None:
    """The default output is verified then removed; the closing line names tools and count."""
    done = build_fixture(builder)
    assert done.returncode == 0, done.stdout + done.stderr
    last = done.stdout.splitlines()[-1]
    assert "mkdocs-material " in last
    assert f"{len(DOCUMENTS)} documentation files" in last
    output = Path((builder / "build-path").read_text(encoding="utf-8"))
    assert not output.exists()


def test_wrapper_keeps_requested_output(builder: Path) -> None:
    """An explicit output directory is checked and survives the wrapper for artifact upload."""
    done = build_fixture(builder, "--site-dir", str(builder / "site"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert (builder / "site/index.html").is_file()
    checked = (builder / "checked-path").read_text(encoding="utf-8")
    assert checked == str(builder / "site")


def test_planted_bad_site_fails_the_wrapper(builder: Path) -> None:
    """A site the check refuses fails the build, so the workflow uploads nothing."""
    (builder / "bad-site").touch()
    done = build_fixture(builder, "--site-dir", str(builder / "site"))
    assert done.returncode == 1
    assert "PASS" not in done.stdout


@pytest.mark.parametrize("relative", [False, True])
def test_wrapper_uses_the_named_tool_environment(builder: Path, relative: bool) -> None:
    """The tools come from --venv, also when the checkout has no .venv."""
    (builder / ".venv").rename(builder / "elsewhere")
    assert "run make tools" in build_fixture(builder).stderr
    named = f"{builder.name}/elsewhere" if relative else str(builder / "elsewhere")
    done = build_fixture(builder, "--venv", named)
    assert done.returncode == 0, done.stdout + done.stderr


def test_make_docs_passes_its_tool_environment() -> None:
    """The docs target honours VENV like the other tool targets."""
    done = subprocess.run(
        ["make", "--no-print-directory", "-n", "-o", "tools", "docs", "VENV=/planted/tools"],
        cwd=ROOT,
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    assert done.stdout.splitlines()[-1] == (
        'bash scripts/ci/mkdocs-build.sh --venv "/planted/tools"'
    )


def test_wrapper_builds_below_a_symlinked_temporary_folder(
    builder: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The folder the wrapper makes itself is used by its real path and removed."""
    (builder / "scratch").mkdir()
    (builder / "alias").symlink_to(builder / "scratch", target_is_directory=True)
    monkeypatch.setenv("TMPDIR", str(builder / "alias"))
    done = build_fixture(builder)
    assert done.returncode == 0, done.stdout + done.stderr
    used = Path((builder / "build-path").read_text(encoding="utf-8"))
    assert used.parent == (builder / "scratch").resolve()
    assert list((builder / "scratch").iterdir()) == []


@pytest.mark.parametrize(
    "name", ["mkdocs.yml", "docs/index.md", "tools/docs_site.py", "tools/site_check.py", "docs"]
)
def test_planted_symlink_input_refused(builder: Path, name: str) -> None:
    """Each direct input refuses a symlink even when its target is readable."""
    original = builder / name
    moved = original.with_name(original.name + ".real")
    original.rename(moved)
    original.symlink_to(moved)
    done = build_fixture(builder)
    assert done.returncode != 0
    assert "symlink" in done.stderr
    assert not (builder / "build-path").exists()


def test_planted_nested_symlink_input_refused(builder: Path) -> None:
    """A dangling nested input is rejected before MkDocs follows any symlinks."""
    (builder / "docs/assets/planted.svg").symlink_to(builder / "absent.svg")
    done = build_fixture(builder)
    assert done.returncode != 0
    assert "symlink input refused" in done.stderr


@pytest.mark.parametrize("tail", ["", "/", "//", "/.", "/nested", "/nested/"])
def test_planted_symlink_output_refused(builder: Path, tail: str) -> None:
    """Neither an output symlink nor a symlink ancestor may redirect build writes."""
    destination = builder / "output"
    destination.mkdir()
    (destination / "sentinel").write_text("keep", encoding="utf-8")
    alias = builder / "alias"
    alias.symlink_to(destination, target_is_directory=True)
    done = build_fixture(builder, "--site-dir", f"{alias}{tail}")
    assert done.returncode != 0
    assert "symlink" in done.stderr
    assert (destination / "sentinel").read_text(encoding="utf-8") == "keep"
    assert not (builder / "build-path").exists()


@pytest.mark.parametrize("tail", ["", "/"])
def test_planted_symlink_root_refused(builder: Path, tail: str) -> None:
    """The checkout may not be named through a symlink, with or without a trailing slash."""
    alias = builder.parent / f"{builder.name}-alias"
    alias.symlink_to(builder, target_is_directory=True)
    done = build_fixture(builder, "--root", f"{alias}{tail}")
    assert done.returncode != 0
    assert "symlink path refused" in done.stderr
    assert not (builder / "build-path").exists()


@pytest.mark.parametrize("name", ["tools", "hidden", "file"])
def test_planted_output_in_use_refused(builder: Path, name: str) -> None:
    """MkDocs empties its output folder, so a folder with files and a plain file are refused."""
    (builder / "hidden").mkdir()
    (builder / "hidden/.keep").write_text("kept", encoding="utf-8")
    (builder / "file").write_text("kept", encoding="utf-8")
    before = {path: path.read_bytes() for path in builder.rglob("*") if path.is_file()}
    done = build_fixture(builder, "--site-dir", str(builder / name))
    assert done.returncode == 1
    reason = "output is not a folder" if name == "file" else "output folder is not empty"
    assert f"{reason}: {builder / name}" in done.stderr
    assert {path: path.read_bytes() for path in builder.rglob("*") if path.is_file()} == before


def test_wrapper_accepts_an_empty_output_folder(builder: Path) -> None:
    """A folder the caller made for the site is fine as long as it holds nothing."""
    (builder / "site").mkdir()
    done = build_fixture(builder, "--site-dir", str(builder / "site"))
    assert done.returncode == 0, done.stdout + done.stderr
    assert (builder / "site/index.html").is_file()


def test_planted_nested_symlink_output_refused(builder: Path) -> None:
    """A pre-existing output tree may not contain symlinks either."""
    output = builder / "output"
    output.mkdir()
    (output / "alias").symlink_to(builder / "Makefile")
    done = build_fixture(builder, "--site-dir", str(output))
    assert done.returncode != 0
    assert "symlink output refused" in done.stderr


@pytest.mark.parametrize("count", [0, 4096, 4097])
@pytest.mark.parametrize("suffix", ["md", "svg"])
def test_document_count_boundaries(builder: Path, count: int, suffix: str) -> None:
    """Count all inputs, including mixed Markdown and assets, at both size boundaries."""
    for existing in list((builder / "docs").rglob("*")):
        if existing.is_file():
            existing.unlink()
    if count > 0:
        (builder / "docs/index.md").write_text("# Fixture\n", encoding="utf-8")
    for index in range(1, count):
        (builder / f"docs/adr/{index}.{suffix}").write_text("# Fixture\n", encoding="utf-8")
    done = build_fixture(builder)
    assert (done.returncode == 0) == (count == 4096), done.stdout + done.stderr
    if count != 4096:
        if count == 0:
            assert "missing input" in done.stderr or "documentation count" in done.stderr
        else:
            assert "documentation count must be in 1..4096" in done.stderr
        assert not (builder / "build-path").exists()


def test_planted_empty_docs_with_index_check_boundary(builder: Path) -> None:
    """Count check itself rejects 0 files if docs/ were empty; index.md check guards home."""
    for existing in list((builder / "docs").rglob("*")):
        if existing.is_file():
            existing.unlink()
    done = build_fixture(builder)
    assert done.returncode != 0
    assert not (builder / "build-path").exists()


def test_planted_missing_home_output_refused(builder: Path) -> None:
    """A builder exiting zero without the expected artifact is still a failed build."""
    (builder / "no-index").touch()
    done = build_fixture(builder)
    assert done.returncode != 0
    assert "build produced no index.html" in done.stderr
    output = Path((builder / "build-path").read_text(encoding="utf-8"))
    assert not output.exists()


def test_planted_failed_build_with_a_home_page_refused(builder: Path) -> None:
    """A build that fails after it wrote the home page fails the wrapper too."""
    (builder / "fail").touch()
    done = build_fixture(builder)
    assert done.returncode == 3
    assert "PASS" not in done.stdout
    assert not Path((builder / "build-path").read_text(encoding="utf-8")).exists()


@pytest.mark.parametrize("arguments", [("--root",), ("--root", ""), ("--unknown", "x")])
def test_planted_invalid_arguments_refused(builder: Path, arguments: tuple[str, ...]) -> None:
    """Missing, empty and unknown options stop before the builder runs."""
    done = build_fixture(builder, *arguments)
    assert done.returncode != 0
    assert not (builder / "build-path").exists()
