<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# ADR-0147: The documentation site is built from docs

- **Status**: Accepted
- **Date**: 2026-12-26
- **Authors**: Lusoris

## Context

The guides and decision records under `docs/` explain how to adopt shared
workflows, configure Renovate presets, pin actions and runners, review
workflow permissions and maintain this repository, while `README.md` serves
readers browsing the repository on the forge.

Publishing a documentation site at `https://plurano.github.io/horistes/`
through GitHub Pages makes the guides searchable and navigable without a local
checkout. Source Markdown files under `docs/` link to repository files outside
`docs/` (`../README.md`, `../../default.json`, `../../tools/...`) so that
links work in the forge's Markdown view. At the same time, every host a
workflow reaches must be declared in [`hosts.toml`](../../hosts.toml)
([ADR-0003](0003-declared-hosts.md)), gate tools come from the hash-locked
[`requirements/tools.txt`](../../requirements/tools.txt), and built pages must
make no runtime requests to outside font, script, image or style hosts.

## Decision

- The documentation site is built from `docs/` with Material for MkDocs
  ([`mkdocs.yml`](../../mkdocs.yml)) using `--strict` and `validation` set to
  `warn` for `omitted_files`, `absolute_links`, `unrecognized_links` and
  `anchors`.
- [`docs/index.md`](../index.md) is the physical landing page of the site;
  [`README.md`](../../README.md) remains the front page on the forge.
- [`docs/status.md`](../status.md) records current release status, what works
  today, known gaps from the release notes and guides, and the forge
  milestones link without promising dates.
- Navigation tabs put consumer tasks first (`Home`, `Start`, `Guide`,
  `Reference`, `Status`) and `Development` last. Individual decision records
  stay out of the sidebar (`not_in_nav`) and remain reachable from
  [`docs/adr/README.md`](README.md) and search.
- [`tools/docs_site.py`](../../tools/docs_site.py) rewrites relative links and
  image destinations that leave `docs/` to
  `https://github.com/plurano/horistes/blob/main/...` or `tree/main/...`
  during the MkDocs build. It changes the links the Markdown parser found, not
  the Markdown text, so code, comments and tracked files stay as they are. Raw
  HTML links are not rewritten; a test refuses a local link of a built page
  that has no target. The hook also takes out the mark in the theme's
  repository link that makes the theme script ask the forge API for star and
  fork counts in the reader's browser; the link itself stays.
- Theme styling ([`docs/stylesheets/horistes.css`](../stylesheets/horistes.css))
  and subset Inter and JetBrains Mono web fonts under `docs/assets/fonts/`
  ([`inter/vendor.json`](../assets/fonts/inter/vendor.json),
  [`jetbrains-mono/vendor.json`](../assets/fonts/jetbrains-mono/vendor.json))
  are copied from `vidiko/vmafx` with `font: false`, SIL Open Font License 1.1
  text in [`LICENSES/OFL-1.1.txt`](../../LICENSES/OFL-1.1.txt) and file
  annotations in [`REUSE.toml`](../../REUSE.toml). Diagrams on the site use
  self-hosted light and dark static SVGs; no Mermaid runtime loader or
  `mermaid` fence class is configured.
- `mkdocs-material` is listed in
  [`requirements/tools.in`](../../requirements/tools.in) and compiled into
  [`requirements/tools.txt`](../../requirements/tools.txt) with
  `make requirements`, so `make docs` (part of `make verify`) and CI use the
  same hash-pinned packages through
  [`scripts/ci/mkdocs-build.sh`](../../scripts/ci/mkdocs-build.sh).
- [`.github/workflows/pages.yml`](../../.github/workflows/pages.yml) builds and
  deploys the site to GitHub Pages on pushes to `main` (without a path filter)
  and on `workflow_dispatch`, without `pull_request` triggers or
  `actions/configure-pages`. Its outside actions and PyPI tool hosts are
  declared in [`hosts.toml`](../../hosts.toml).

### Alternatives

- **Use `README.md` as the virtual home page.** Rejected: the forge front page
  and the documentation site landing page serve different reading paths, and
  sharing one file couples `README.md` changes to site navigation and causes
  cross-branch conflicts.
- **Keep `mkdocs-material` in a separate lock file.** Rejected: a second lock
  file splits `pip-compile` updates and tool installation when `make verify`
  already installs [`requirements/tools.txt`](../../requirements/tools.txt) to
  run `make docs`.
- **Load fonts or diagram scripts from outside hosts.** Rejected: third-party
  font and script CDNs send reader requests to outside hosts at page load and
  fail offline; vendored subset fonts and static SVGs keep built pages
  self-contained.

## Consequences

- **Positive**: pull requests verify the strict site build inside `make verify`,
  source links in `docs/` keep working on the forge, and built HTML and CSS
  make no requests to outside hosts.
- **Negative**: [`docs/stylesheets/horistes.css`](../stylesheets/horistes.css)
  and `docs/assets/fonts/` copy the theme and font bundle from `vidiko/vmafx`
  until a shared documentation preset replaces them.
- **Negative**: adding `mkdocs-material` to
  [`requirements/tools.in`](../../requirements/tools.in) enlarges the shared
  tool environment installed by `make tools`.
- **Neutral**: decision records are navigated through
  [`docs/adr/README.md`](README.md) and search rather than individual sidebar
  entries.

## Verification

- `make docs` runs [`scripts/ci/mkdocs-build.sh`](../../scripts/ci/mkdocs-build.sh)
  with `mkdocs build --strict`.
- [`tests/test_docs_site.py`](../../tests/test_docs_site.py) checks relative
  link rewriting, unchanged code, the target of every local link in the built
  pages, wrapper symlink and boundary refusals, the strict build of
  the real tree, absence of outside hosts in built HTML and CSS (with a
  planted outside font refused), absence of the forge API mark on every page, navigation coverage and tab order
  (`Development` last), relative targets in [`docs/index.md`](../index.md), and
  equality between the hero render snippet and its source in
  [`docs/adoption.md`](../adoption.md).
- `make check-hosts`, `make verify-reuse`, `make check-links` and
  `make check-examples` verify workflow host declarations, font licence
  metadata and Markdown links and fenced examples.

## Revisit trigger

Revisit when a shared documentation theme preset lands and can replace the
copied stylesheet and vendored fonts.

## References

- [ADR-0003: Every host a workflow reaches is declared](0003-declared-hosts.md).
- [ADR-0023: The repository is named Horistes, and the rename comes before the first release](0023-the-name-is-horistes.md).
- MkDocs and Material for MkDocs configuration (`font: false`, `not_in_nav`,
  `validation`, `hooks`), verified against the pinned release in
  [`requirements/tools.txt`](../../requirements/tools.txt) on 2026-12-26.
