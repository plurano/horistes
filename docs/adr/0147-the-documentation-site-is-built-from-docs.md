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
  the Markdown text, so code, comments and tracked files stay as they are. A
  link to a repository file that does not exist fails the build. Raw HTML links
  are not rewritten. An image outside `docs/` fails the build check, because the
  page would need it from the forge. The hook also takes out the mark in the theme's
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
- Two guards keep the site from asking other hosts by mistake: a theme update, a
  copied badge or a font link. They are no barrier against an author who hides
  an address on purpose. Every page comes from reviewed Markdown in this
  repository, and that review is the barrier.
- The first guard is a content security policy that opens every page, set by the
  build hook before anything else in the page. With it the browser loads files
  of the site itself, inline scripts and styles, and pictures embedded in a
  style. It refuses styles, scripts, fonts, pictures, media, frames and script
  requests of another host, however the address is written.
- The second guard is a check of the finished site. After each build the wrapper runs
  [`tools/site_check.py`](../../tools/site_check.py) on the built pages. The
  build fails when a page does not open with the exact start the theme writes
  and this policy, when the site
  holds a kind of file the check does not know, when a page holds the mark that
  asks the forge API, and when a local file or heading named by a link, a source
  attribute, a `url()` or an `@import` is not part of the site. It also searches
  pages and styles for outside addresses, so a font or picture the policy would
  block fails the build and does not leave a gap on the page. Both searches know
  the usual forms, not every one a browser reads.
  The Pages workflow uses the same wrapper, so it uploads only a site that
  passed.
- Links to other hosts work. The policy does not cover an early connection
  (`preconnect`, `dns-prefetch`), a prerendered page, a redirect by markup or
  script, or what a worker script of the site itself asks for. The search
  refuses the markup forms of these when they are written in the usual way.
- [`.github/workflows/pages.yml`](../../.github/workflows/pages.yml) builds and
  deploys the site to GitHub Pages on pushes to `main` only, without a path
  filter, a `pull_request` trigger or `actions/configure-pages`. It has no start
  by hand: the forge ignores case when it compares a branch name in an
  expression or the name of a queue, so a branch `Main` would pass a condition
  on `main` and share its queue. A run builds the state `main` has when the
  build starts, not the commit that started the run, and the runs go one after
  the other. A repeated older run therefore publishes the current pages. The
  uploaded site carries the number of the attempt that built it, and the deploy
  job takes only that of its own attempt, so a repeat of the failed jobs alone
  finds no site and stops. To publish again, re-run all jobs of any run. As a
  second barrier, the `github-pages` environment accepts deployments from `main`
  only; that is a setting of the repository. Outside actions and PyPI tool hosts are declared in [`hosts.toml`](../../hosts.toml).
- The wrapper builds only into a new or empty folder, because MkDocs empties the
  output folder first. It takes at most 4096 source files, and the check accepts
  up to 8192 files of a finished site.

### Alternatives

- **Prove by a search alone that pages name no other host.** Rejected: the
  search has to read HTML and CSS exactly as each browser does. A review found
  forms that passed it and still reached another host in Chrome.
- **Refuse raw HTML in `docs/`.** Rejected: the front page needs a few elements
  Markdown does not have, and the theme brings its own markup and scripts, which
  such a rule would not see.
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
  source links in `docs/` keep working on the forge, and a page that would ask
  another host by mistake fails the build or is stopped by the browser.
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
  with `mkdocs build --strict` and then
  [`tools/site_check.py`](../../tools/site_check.py) on the result.
- [`tests/test_docs_site.py`](../../tests/test_docs_site.py) checks relative
  link rewriting and unchanged code.
- [`tests/test_site_check.py`](../../tests/test_site_check.py) checks the strict
  build of the real tree, the target of every local link in the built pages,
  the policy at the start of every page, absence of outside hosts in built HTML
  and CSS (with a planted outside font refused) and absence of the forge API
  mark on every page.
- [`tests/test_mkdocs_build.py`](../../tests/test_mkdocs_build.py) checks the
  symlink and boundary refusals of the build script.
- [`tests/test_docs_navigation.py`](../../tests/test_docs_navigation.py) checks
  navigation coverage and tab order (`Development` last), relative targets in
  [`docs/index.md`](../index.md), and equality between the hero render snippet
  and its source in [`docs/adoption.md`](../adoption.md).
- [`tests/test_pages_workflow.py`](../../tests/test_pages_workflow.py) holds the
  Pages workflow to a build of the current `main` and to a site of its own
  attempt.
- `make check-hosts`, `make verify-reuse`, `make check-links` and
  `make check-examples` verify workflow host declarations, font licence
  metadata and Markdown links and fenced examples.
- Pages with outside addresses in markup, styles and scripts were opened in
  headless Chrome 159 with and without the policy. Each reached the other host
  without it. With it none of the styles, scripts, fonts, pictures, frames and
  requests did; a prerendered page, a redirect and a worker script still did.
  The built site reported no violation, and its search returned results.

## Revisit trigger

Revisit when a shared documentation theme preset lands and can replace the
copied stylesheet and vendored fonts, and when `docs/` takes pages that nobody
of this repository reviews.

## References

- [ADR-0003: Every host a workflow reaches is declared](0003-declared-hosts.md).
- [ADR-0023: The repository is named Horistes, and the rename comes before the first release](0023-the-name-is-horistes.md).
- MkDocs and Material for MkDocs configuration (`font: false`, `not_in_nav`,
  `validation`, `hooks`), verified against the pinned release in
  [`requirements/tools.txt`](../../requirements/tools.txt) on 2026-12-26.
