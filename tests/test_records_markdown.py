# SPDX-FileCopyrightText: 2026 Lusoris <lusoris@pm.me>
# SPDX-License-Identifier: EUPL-1.2
"""Markdown block boundaries and parsed test-function evidence."""

from __future__ import annotations

import pytest
import records
from records_cases import NEW, NO_POINTER, OLD, base_repo


@pytest.mark.parametrize(
    ("source", "name", "pointed"),
    [
        ('"""\ndef test_ghost():\n    pass\n"""\n', "test_ghost", False),
        ("# def test_ghost():\n", "test_ghost", False),
        ("def test_real():\n    pass\n", "test_real", True),
        ("async def test_async_real():\n    pass\n", "test_async_real", True),
    ],
    ids=["string-ghost", "comment-ghost", "real", "async-real"],
)
def test_planted_test_pointer_requires_ast_definition(tree, source, name, pointed):
    repo = base_repo(tree)
    repo.write({"tests/test_indexed.py": source})
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", "tracked test definitions")
    repo.write({NEW: f"## Decision\n\nThe app retries (`{name}()`).\n"})
    problems, changed, judged = records.check_records(repo.root, "main")
    assert (changed, judged) == (1, 1)
    assert problems == ([] if pointed else [f"{NEW}:3: claim under 'Decision' {NO_POINTER}"])


def test_planted_unparseable_test_source_fails_closed(tree):
    repo = base_repo(tree)
    repo.write({"tests/test_broken.py": "def test_broken(:\n"})
    repo.git("add", "-A")
    with pytest.raises(records.ciwf.ReadError, match="tests/test_broken.py.*parse"):
        records.read_tree(repo.root)


def test_planted_test_ast_node_limit_fails_closed(tree, monkeypatch):
    repo = base_repo(tree)
    monkeypatch.setattr(records, "MAX_AST_NODES", 1, raising=False)
    with pytest.raises(records.ciwf.ReadError, match="tests/test_app.py.*AST node limit 1"):
        records.read_tree(repo.root)


@pytest.mark.parametrize("blank", ["", " \t ", "\r"], ids=["empty", "whitespace", "crlf"])
def test_planted_backticks_across_blank_lines_do_not_expose_comments(blank):
    text = f"## Context\n\nParagraph ends `\n{blank}\n<!-- hidden 42 -->\n\nAnother ends `\n"
    masked = records.visible_text(text)
    assert masked == text.replace("<!-- hidden 42 -->", " " * len("<!-- hidden 42 -->"))
    tree = records.Tree(frozenset(), "", frozenset())
    assert [p for block in records.blocks(text) for p in records.judge(NEW, block, tree)] == []
    assert records.code_spans(text) == []


def test_code_span_block_boundary_agrees_with_link_and_number_checks():
    text = "Before `\n\n42 [evidence](https://example.invalid)\n\nAfter `"
    block = records.Block("Context", 1, [text])
    assert records.code_spans(text) == []
    assert records.states_number(block)
    assert records.points_somewhere(block, NEW, records.Tree(frozenset(), "", frozenset()))


@pytest.mark.parametrize(
    ("text", "expected", "stripped"),
    [
        pytest.param("`span`\n\nafter", [(0, 6, "span")], "\n\nafter", id="closes-before-blank"),
        pytest.param("`before\n\nafter`", [], "`before\n\nafter`", id="blank-line-blocks-span"),
        pytest.param(
            "`open``later`` tail", [(5, 14, "later")], "`open tail", id="failed-opener-closer-opens"
        ),
        pytest.param(
            "```open``later``", [(7, 16, "later")], "```open", id="longer-opener-shorter-later-span"
        ),
        pytest.param(
            "``unclosed `valid`!", [(11, 18, "valid")], "``unclosed !", id="unclosed-then-valid"
        ),
        pytest.param(
            "`unclosed\n\n`valid`",
            [(11, 18, "valid")],
            "`unclosed\n\n",
            id="blank-reset-then-valid",
        ),
        pytest.param(
            "`before\r\n \r\nafter`", [], "`before\r\n \r\nafter`", id="crlf-spaced-blank-break"
        ),
        pytest.param("`before\r\nafter`", [(0, 15, "before\r\nafter")], "", id="single-crlf-keeps"),
        pytest.param(
            "pre `` a ` b `` post", [(4, 15, " a ` b ")], "pre  post", id="doubled-with-inner-tick"
        ),
        pytest.param("", [], "", id="empty"),
        pytest.param("plain text", [], "plain text", id="no-backticks"),
        pytest.param("`", [], "`", id="single-dangling-tick"),
    ],
)
def test_code_span_helpers_positive_negative_and_boundaries(text, expected, stripped):
    found = [(m.start(), m.end(), m.group("code")) for m in records.iter_code_spans(text)]
    assert found == expected
    assert records.strip_code_spans(text) == stripped


@pytest.mark.parametrize(
    ("text", "pos", "expected"),
    [
        pytest.param("`span`\n\nafter", 0, (0, 6, "span"), id="at-opener-before-blank"),
        pytest.param("`` a ` b ``", 0, (0, 11, " a ` b "), id="at-doubled-opener"),
        pytest.param("`before\n\nafter`", 0, None, id="blank-between-opener-and-closer"),
        pytest.param("`before\r\n \r\nafter`", 0, None, id="crlf-blank-break"),
        pytest.param("``a``", 1, None, id="inside-matched-opener-run"),
        pytest.param("``a`", 1, None, id="inside-unmatched-opener-run"),
        pytest.param("```a`", 2, None, id="deep-inside-opener-run"),
        pytest.param("plain", 0, None, id="non-backtick-position"),
        pytest.param("`a`", 3, None, id="at-end-of-string"),
        pytest.param("`x\n## h`", 0, None, id="atx-heading-breaks"),
        pytest.param("`x\n   # h`", 0, None, id="indented-heading-breaks"),
        pytest.param("`x\n    # h`", 0, (0, 11, "x\n    # h"), id="code-indent-keeps"),
        pytest.param("`x\n#tag`", 0, (0, 8, "x\n#tag"), id="hash-without-space-keeps"),
        pytest.param("`x\n<!-- c -->`", 0, None, id="html-comment-breaks"),
        pytest.param("`x\n<div>y`", 0, None, id="block-tag-breaks"),
        pytest.param("`x\n<span>y`", 0, (0, 11, "x\n<span>y"), id="inline-tag-keeps"),
        pytest.param("`x\n```\ny`", 0, None, id="fence-breaks"),
        pytest.param("`x\n> q`", 0, None, id="quote-breaks"),
        pytest.param("`x\n- - -\ny`", 0, None, id="thematic-break-breaks"),
        pytest.param("`x\n- item`", 0, None, id="bullet-breaks"),
        pytest.param("`x\n-item`", 0, (0, 9, "x\n-item"), id="dash-without-space-keeps"),
        pytest.param("`x\n1. item`", 0, None, id="ordered-one-breaks"),
        pytest.param("`x\n2. item`", 0, (0, 11, "x\n2. item"), id="ordered-two-keeps"),
    ],
)
def test_code_span_at_positions(text, pos, expected):
    match = records.code_span_at(text, pos)
    actual = None if match is None else (match.start(), match.end(), match.group("code"))
    assert actual == expected


def test_planted_span_across_headings_keeps_comment_masked():
    """A heading ends the paragraph, so the comment between two headings stays hidden."""
    text = "Before `\n## Context\n<!-- hidden 42 -->\n## Next `\n"
    visible = records.visible_text(text)
    assert "42" not in visible
    assert len(visible) == len(text)


@pytest.mark.parametrize(
    "indent", ["", " ", "  ", "   "], ids=["outside", "outside-one", "nested", "nested-three"]
)
def test_planted_list_heading_cannot_change_outer_section(indent):
    text = f"## Decision\n\n- See `tools/app.py`.\n{indent}## Context\n\nThe app retries.\n"
    found = records.blocks(text)
    tree = records.Tree(frozenset({"tools/app.py"}), "", frozenset())
    problems = [p for block in found for p in records.judge(NEW, block, tree)]
    assert problems == (
        [f"{NEW}:6: claim under 'Decision' {NO_POINTER}"] if len(indent) >= 2 else []
    )


@pytest.mark.parametrize("pointed", [False, True], ids=["split-pointer", "both-pointed"])
def test_planted_added_blank_binds_neighbouring_blocks(tree, pointed):
    repo = base_repo(tree)
    claim = "The app retries." + (" See `tools/app.py`." if pointed else "") + "\n"
    pointer = "See `tools/app.py`.\n"
    before = "## Decision\n\n" + claim + pointer
    repo.write({OLD: before})
    repo.git("add", "-A")
    repo.git("commit", "-q", "-m", "accepted pointed block")
    repo.write({OLD: before.replace(claim + pointer, claim + "\n" + pointer)})
    problems, changed, judged = records.check_records(repo.root, "main")
    assert (changed, judged) == (1, 2)
    assert problems == ([] if pointed else [f"{OLD}:3: claim under 'Decision' {NO_POINTER}"])
