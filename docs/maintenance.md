<!--
SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
SPDX-License-Identifier: EUPL-1.2
-->

# Maintaining Horistes

[Horistes](../README.md) · [Workflows](../README.md#workflows) · [Actions](../README.md#actions) · [Updates](../README.md#updates)

| Task | Guide |
| :--- | :--- |
| Find a file or run `make verify-all` | [Layout](#layout) · [Gate prerequisites](#gate) |
| Check a published release | [Reading a release back](adoption.md#reading-a-release-back) |
| Update CI dependencies | [Action pins](pins.md#action-pins) · [Runner labels](pins.md#runner-labels) |
| Understand a design choice | [Decision records](adr/README.md) |

## Layout

| Path | Content |
| :--- | :--- |
| `.github/workflows/` | reusable workflows, this repository's own gate (`ci.yml`), its callers (`licence-check.yml`) and scheduled checks (`codeql.yml`, `image-age.yml`, `pins.yml`) |
| `actions/<name>/` | composite steps ([ADR-0058](adr/0058-shared-installer-actions.md)) |
| `hooks/` | files a consumer keeps as a copy, checked by hook-copy.yml ([ADR-0056](adr/0056-release-please-and-the-commit-hook-are-shared.md)) |
| `templates/callers/` | the caller a consumer keeps, one template per shared workflow ([ADR-0009](adr/0009-caller-templates-in-the-engines-syntax.md)) |
| `tools/` | the checks of the gate, the same-verdict check for a switch, the renderer of the caller templates, the release read-back, the check of action pins and runner labels, and the check of relative Markdown links |
| `tests/` | tests of those checks; each rule has a planted defect that must fail |
| `tests/fixtures/` | planted cases a workflow is run on: `unlicensed` must fail the licence check, `licensed` must pass it ([ADR-0006](adr/0006-planted-case-as-a-fixture.md)); `readback` holds the parameter files of three read releases |
| `apps/` | manifests of the forge apps the workflows use, with their computed rights ([ADR-0029](adr/0029-a-forge-app-drives-the-merge-train.md)) |
| `interface.lock.json` | recorded interface of every workflow and action |
| `hosts.toml` | hosts and outside actions the workflows may reach; a host without a switch has a day it ends and a MEL category ([ADR-0073](adr/0073-suppressions-name-a-mel-category.md)); a host for public repositories only is marked ([ADR-0013](adr/0013-scorecard-behind-a-switch.md)), and its workflow refuses another repository in a job of its own ([ADR-0015](adr/0015-refusal-outside-a-public-repository-is-a-failed-job.md)) that runs on every call and is given the visibility and every such input ([ADR-0026](adr/0026-a-call-that-analyses-nothing-fails.md)) |
| `exceptions.yaml` | exceptions to rules no other list can carry, each with its issue, a MEL category and a day it ends ([ADR-0007](adr/0007-one-own-exception-list.md), [ADR-0073](adr/0073-suppressions-name-a-mel-category.md), [ADR-0086](adr/0086-an-exception-for-a-finding-without-a-file-names-no-path.md)) |
| `docs/adr/` | decision records |

## Gate

`make verify-all` runs locally and in CI. It needs Python 3.12 or
newer, actionlint 1.7.12, gitleaks 8.30.1 and `praetorctl` on the path; the
other tools are installed into `.venv` from `requirements/tools.txt` with their
hashes.

CI also builds the queue-aware linter, compares its actual module checksums
with the lock and runs the queue examples. The local suite uses simulated Go
metadata for installer tests. To repeat the extra check before pushing,
run the two [installation and probe commands](adoption.md#queue-aware-workflow-lint) with Go 1.26 or
newer and network access.

- `make verify` runs this repository's own checks without the engine: YAML and
  Python lint, actionlint and zizmor, the interface record, the host scan, the
  accepted findings and exceptions, the caller templates, the Scorecard
  service's rules, the runner labels, the relative Markdown links and their
  heading anchors (`tools/links.py`, no host asked), the decision records
  changed against `BASE_REF` (`tools/records.py`), the tests and the licence
  headers. The test run measures coverage and fails below the floor
  `fail_under` in `pyproject.toml` (94%), which only goes up;
  `tests/test_coverage_floor.py` holds the floor and the coverage steps of
  the `test` recipe. Each coverage step reads `pyproject.toml` only, so a
  `COVERAGE_RCFILE` in the environment cannot lower the floor. Each run keeps
  its data files in its own temporary directory, so data an earlier or a
  concurrent run left behind cannot change the total. The report shows two
  decimals and a last step compares the total at ten decimals, so a total
  that only rounds up to the floor still fails.
- The shared `Sign-off` workflow matches sign-offs to the author's name and
  email ([ADR-0095](adr/0095-pull-requests-check-the-full-sign-off-ident.md)).
  It applies the same credit rules as the hook and gate to every commit the
  pull request adds ([ADR-0129](adr/0129-the-pull-request-range-judges-credit.md)).
- On a pull request, the gate checks that the test merge has two parents and
  the second is the pull request head. It uses the first parent as `BASE_REF`
  for the interface and commit checks. This excludes commits already on main
  even when the event records an older base.
- The interface check compares the tree with the lock at the merge base of
  `HEAD` and `BASE_REF`, so a branch can lag behind main. Multiple merge bases
  select the tip of `BASE_REF`, and no common ancestor is an input error.
- The tests read the message of every commit between the base of the change
  and `HEAD` (`tests/test_commit_messages.py`), on every run of the gate except
  a merge queue or push run, whose commits the `Sign-off` check has judged on the
  pull request
  ([ADR-0107](adr/0107-public-organisation-repositories-land-through-the-merge-queue.md)). A
  message fails without a `Signed-off-by` trailer, and when it credits
  a tool or a model: a trailer whose key is not `Signed-off-by` or `Migration`,
  a co-author line, or a line that opens with "generated with". The engine's
  own message check passes such a message; this test retires when the pinned
  engine refuses it. The commit-msg hook judges each message by the same rules
  when it is written (`make check-message`, `tools/commit_message.py`), and the
  squash helper runs that hook on the squash message before it sends it
  ([ADR-0072](adr/0072-the-commit-msg-hook-judges-each-message.md),
  [ADR-0074](adr/0074-the-commit-message-judge-runs-on-the-host-python.md)). No
  test reads a squash message when it lands, neither one the forge writes for
  the queue nor one written there by hand.
- No tracked file holds the address this repository had under its working name
  (`tests/test_name.py`): the forge does not redirect a call to it. Two
  accepted records keep it and are named in the test
  ([ADR-0023](adr/0023-the-name-is-horistes.md)).
- Before `make verify-all`, the gate workflow scans every commit of the
  checkout for secrets with gitleaks and its own rules. It refuses a
  `.gitleaks.toml` or `.gitleaksignore` in the tree and ignores allow comments;
  a finding is printed redacted ([ADR-0028](adr/0028-every-commit-is-scanned-for-secrets.md)).
  `tests/test_secret_scan.py` runs the step on planted repositories.
- `make interface-snapshot` rewrites `interface.lock.json` after an interface
  change. A change that breaks a caller also raises the recorded version:
  `interface_minor` while `interface_major` is 0, `interface_major` from 1 on
  ([ADR-0026](adr/0026-a-call-that-analyses-nothing-fails.md)).
- Each line anchor that `.bestpractices.json` links as evidence is derived
  from a pin in `tools/anchors.py`: the source text that opens and closes the
  range, and the answers that must link it. `tests/test_bestpractices.py`
  fails when an anchor matches no pin of its answer or a pin's answer does not
  link it. The `anchors` pre-commit job runs `make check-anchors`, which judges
  the staged contents, so a commit that moves pinned lines is refused until
  `make fix-anchors` runs. After that, stage the repaired `.bestpractices.json`
  (`git add .bestpractices.json`) before you retry the commit: the check
  compares staged anchors against staged sources, not unstaged edits.
  `make fix-anchors` moves anchors through `ANCHORS_BASE`, a revision
  whose files hold the source at the lines the current anchors record (for a
  committed change, usually `git merge-base HEAD main`); `main` works only
  while it still holds those lines, and nothing is written if mapping fails.
  `fix` rechecks the answers and pinned sources just before it replaces the
  file and refuses if they changed; the recheck is best effort. Between the
  recheck and replacement, an edit to `.bestpractices.json` is overwritten;
  an edit to a pinned source stays on disk but may leave the written anchors
  pointing at moved lines, so `tests/test_bestpractices.py` fails. A second
  `make fix-anchors` through the same base then refuses, because the base
  does not hold the lines the first run wrote. Put back the anchors from
  before the first run (`git restore .bestpractices.json` when that run made
  its only uncommitted change), or set each anchor that `check` names to the
  pin lines it reports, then run `make fix-anchors` again.
- The floor job runs the read-back and stranger tests on Python 3.12
  ([ADR-0048](adr/0048-the-python-floor-is-tested-in-ci.md)).

## Documentation site

A push to `main` builds the site from `docs/` and publishes it to GitHub Pages
([`pages.yml`](../.github/workflows/pages.yml),
[ADR-0147](adr/0147-the-documentation-site-is-built-from-docs.md)). To correct a
page, land the correction. To take the whole site away, for example because a
page shows something it must not:

1. Switch the workflow off, or the next push to `main` publishes the site again:
   `gh workflow disable pages.yml --repo plurano/horistes`.
2. Look for a run that is still going, and wait for it or cancel it:
   `gh run list --repo plurano/horistes --workflow pages.yml --limit 5`.
3. On the settings page of the repository, under **Pages**, open the menu beside
   the address of the site and choose **Unpublish site**. This removes the
   current deployment and keeps the settings.
4. Check that the site is gone; this prints `404`:

   ```sh
   curl --silent --output /dev/null --write-out '%{http_code}\n' https://plurano.github.io/horistes/
   ```

   Ask for the page that caused the withdrawal as well. A copy in a browser or a
   proxy can answer longer.

What was published stays in the history of the repository. A secret that was on a
page counts as leaked and is replaced.

To publish again, switch the workflow on with
`gh workflow enable pages.yml --repo plurano/horistes` and re-run all jobs of its
newest run; the run builds the current `main`.
