"""Unit tests for the normative parity comparison operator.

These prove the operator on synthetic captures - no browser involved:

- node sets compare order-insensitively;
- a role / name / value mismatch is caught;
- a UID-target difference is caught;
- a text difference is caught.
"""

from __future__ import annotations

import json

import pytest
from parity_comparison import (
    PageCapture,
    ParityResult,
    SnapshotNode,
    capture_from_dict,
    capture_to_dict,
    compare_captures,
    compare_corpus,
    compare_superset,
    corpus_covers,
    corpus_from_dict,
    corpus_matches,
    corpus_to_dict,
)
from parity_corpus import CORPUS
from parity_engines import NodeEngine, nodes_from_snapshot_tree


def _capture(page_id="p", nodes=(), uid_targets=None, text="") -> PageCapture:
    return PageCapture(
        page_id=page_id,
        url=f"file:///{page_id}.html",
        nodes=tuple(nodes),
        uid_targets=dict(uid_targets or {}),
        text=text,
    )


def _base_nodes() -> tuple[SnapshotNode, ...]:
    return (
        SnapshotNode(role="heading", name="Title", value=None),
        SnapshotNode(role="textbox", name="Email", value="a@b.com"),
        SnapshotNode(role="button", name="Submit", value=None),
    )


# --------------------------------------------------------------------------- #
# Order-insensitivity
# --------------------------------------------------------------------------- #


def test_node_set_is_order_insensitive():
    """A shuffled node set with identical tuples matches."""
    base = _capture(nodes=_base_nodes())
    shuffled = _capture(nodes=tuple(reversed(_base_nodes())))
    result = compare_captures(base, shuffled)
    assert result.matched
    assert result.diffs == ()


def test_duplicate_nodes_are_a_multiset_not_a_set():
    """Two identical nodes are not the same as one - multiplicity matters."""
    two = _capture(nodes=(SnapshotNode("button", "Go"), SnapshotNode("button", "Go")))
    one = _capture(nodes=(SnapshotNode("button", "Go"),))
    result = compare_captures(two, one)
    assert not result.matched
    assert any(d.dimension == "node_set" for d in result.diffs)


# --------------------------------------------------------------------------- #
# Role / name / value mismatches
# --------------------------------------------------------------------------- #


def test_role_mismatch_is_caught():
    base = _capture(nodes=(SnapshotNode("button", "Submit"),))
    cand = _capture(nodes=(SnapshotNode("link", "Submit"),))
    result = compare_captures(base, cand)
    assert not result.matched
    assert all(d.dimension == "node_set" for d in result.diffs)


def test_name_mismatch_is_caught():
    base = _capture(nodes=(SnapshotNode("button", "Submit"),))
    cand = _capture(nodes=(SnapshotNode("button", "Send"),))
    result = compare_captures(base, cand)
    assert not result.matched
    assert any("Submit" in d.detail for d in result.diffs)
    assert any("Send" in d.detail for d in result.diffs)


def test_value_mismatch_is_caught():
    base = _capture(nodes=(SnapshotNode("textbox", "Email", "a@b.com"),))
    cand = _capture(nodes=(SnapshotNode("textbox", "Email", "x@y.com"),))
    result = compare_captures(base, cand)
    assert not result.matched
    assert all(d.dimension == "node_set" for d in result.diffs)


def test_value_is_part_of_the_key_not_ignored():
    """None value and empty-string value are distinct tuples."""
    base = _capture(nodes=(SnapshotNode("textbox", "Email", None),))
    cand = _capture(nodes=(SnapshotNode("textbox", "Email", ""),))
    assert not compare_captures(base, cand).matched


def test_uid_and_backend_node_do_not_affect_node_set_equality():
    """Different UID strings / backend nodes still match on (role, name, value)."""
    base = _capture(nodes=(SnapshotNode("button", "Go", None, uid="1", backend_node="A"),))
    cand = _capture(nodes=(SnapshotNode("button", "Go", None, uid="9", backend_node="Z"),))
    assert compare_captures(base, cand).matched


# --------------------------------------------------------------------------- #
# UID-target resolution
# --------------------------------------------------------------------------- #


def test_uid_target_difference_is_caught():
    """Same node set, but a UID resolves to a different backend node."""
    nodes = (SnapshotNode("button", "Go"),)
    base = _capture(nodes=nodes, uid_targets={"#go": "html>body>button#go"})
    cand = _capture(nodes=nodes, uid_targets={"#go": "html>body>div>button#go"})
    result = compare_captures(base, cand)
    assert not result.matched
    assert [d.dimension for d in result.diffs] == ["uid_target"]


def test_uid_missing_in_candidate_is_caught():
    base = _capture(uid_targets={"#go": "path-a"})
    cand = _capture(uid_targets={})
    result = compare_captures(base, cand)
    assert not result.matched
    assert result.diffs[0].dimension == "uid_target"


def test_uid_extra_in_candidate_is_caught():
    base = _capture(uid_targets={})
    cand = _capture(uid_targets={"#go": "path-a"})
    result = compare_captures(base, cand)
    assert not result.matched
    assert result.diffs[0].dimension == "uid_target"


def test_matching_uid_targets_pass():
    targets = {"#go": "path-a", "#stop": "path-b"}
    assert compare_captures(
        _capture(uid_targets=targets), _capture(uid_targets=dict(targets))
    ).matched


# --------------------------------------------------------------------------- #
# Text extraction
# --------------------------------------------------------------------------- #


def test_text_difference_is_caught():
    base = _capture(text="Hello world")
    cand = _capture(text="Hello  world")
    result = compare_captures(base, cand)
    assert not result.matched
    assert [d.dimension for d in result.diffs] == ["text"]


def test_text_compared_exactly_including_whitespace():
    assert not compare_captures(_capture(text="a\nb"), _capture(text="a b")).matched
    assert compare_captures(_capture(text="a\nb"), _capture(text="a\nb")).matched


# --------------------------------------------------------------------------- #
# All dimensions together
# --------------------------------------------------------------------------- #


def test_full_match_across_all_dimensions():
    base = _capture(
        nodes=_base_nodes(),
        uid_targets={"#email": "html>body>form#f>input#email"},
        text="Title\nEmail\nSubmit",
    )
    cand = _capture(
        nodes=tuple(reversed(_base_nodes())),
        uid_targets={"#email": "html>body>form#f>input#email"},
        text="Title\nEmail\nSubmit",
    )
    assert compare_captures(base, cand).matched


def test_one_diff_per_broken_dimension():
    base = _capture(
        nodes=(SnapshotNode("button", "Go"),),
        uid_targets={"#go": "a"},
        text="one",
    )
    cand = _capture(
        nodes=(SnapshotNode("link", "Go"),),
        uid_targets={"#go": "b"},
        text="two",
    )
    dims = {d.dimension for d in compare_captures(base, cand).diffs}
    assert dims == {"node_set", "uid_target", "text"}


# --------------------------------------------------------------------------- #
# Corpus-level comparison
# --------------------------------------------------------------------------- #


def test_compare_corpus_matches_when_all_pages_match():
    base = {"a": _capture("a", text="x"), "b": _capture("b", text="y")}
    cand = {"a": _capture("a", text="x"), "b": _capture("b", text="y")}
    results = compare_corpus(base, cand)
    assert corpus_matches(results)


def test_compare_corpus_flags_a_page_missing_from_candidate():
    base = {"a": _capture("a"), "b": _capture("b")}
    cand = {"a": _capture("a")}
    results = compare_corpus(base, cand)
    assert not corpus_matches(results)
    assert not results["b"].matched


def test_compare_corpus_flags_a_page_missing_from_baseline():
    base = {"a": _capture("a")}
    cand = {"a": _capture("a"), "b": _capture("b")}
    results = compare_corpus(base, cand)
    assert not corpus_matches(results)
    assert not results["b"].matched


def test_parity_result_matched_property():
    assert ParityResult("p").matched
    assert not ParityResult(
        "p", (compare_captures(_capture(text="x"), _capture(text="y")).diffs[0],)
    ).matched


# --------------------------------------------------------------------------- #
# Serialization round-trip (a baseline persists as JSON between engine runs)
# --------------------------------------------------------------------------- #


def test_capture_json_round_trip_preserves_equality():
    original = _capture(
        nodes=_base_nodes(),
        uid_targets={"#email": "path-a"},
        text="Title\nEmail\nSubmit",
    )
    restored = capture_from_dict(json.loads(json.dumps(capture_to_dict(original))))
    # A round-tripped baseline must still compare equal to a fresh identical run.
    assert compare_captures(original, restored).matched
    assert restored.nodes == original.nodes
    assert restored.uid_targets == original.uid_targets
    assert restored.text == original.text


def test_corpus_json_round_trip():
    corpus = {
        "plain": _capture("plain", nodes=(SnapshotNode("heading", "Hi"),), text="Hi"),
        "form": _capture("form", uid_targets={"#go": "path"}, text="form"),
    }
    restored = corpus_from_dict(json.loads(json.dumps(corpus_to_dict(corpus))))
    assert corpus_matches(compare_corpus(corpus, restored))


# --------------------------------------------------------------------------- #
# Superset gate (ticket #41): candidate must COVER baseline, may report more.
# --------------------------------------------------------------------------- #


def test_superset_passes_when_candidate_adds_nodes():
    """Native's extra AX-internal detail is allowed: candidate ⊇ baseline matches."""
    base = _capture(nodes=(SnapshotNode("button", "Go"),))
    cand = _capture(
        nodes=(
            SnapshotNode("button", "Go"),
            SnapshotNode("InlineTextBox", "Go"),  # extra detail native surfaces
            SnapshotNode("generic", ""),
        )
    )
    assert compare_superset(base, cand).matched


def test_superset_fails_when_candidate_misses_a_baseline_node():
    base = _capture(nodes=(SnapshotNode("button", "Go"), SnapshotNode("heading", "Hi")))
    cand = _capture(nodes=(SnapshotNode("button", "Go"),))
    result = compare_superset(base, cand)
    assert not result.matched
    assert any("not covered" in d.detail and "heading" in d.detail for d in result.diffs)


def test_superset_respects_multiplicity():
    """Two baseline buttons need two in the candidate; one is under-coverage."""
    base = _capture(nodes=(SnapshotNode("button", "Go"), SnapshotNode("button", "Go")))
    cand = _capture(nodes=(SnapshotNode("button", "Go"),))
    assert not compare_superset(base, cand).matched


def test_superset_allows_candidate_only_uid_but_requires_baseline_uids():
    """Native may resolve extra UIDs (shadow/iframe), but must cover baseline UIDs."""
    base = _capture(uid_targets={"#a": "path-a"})
    cand = _capture(uid_targets={"#a": "path-a", "#framed": "path-framed"})
    assert compare_superset(base, cand).matched  # extra #framed is a superset, ok

    missing = compare_superset(_capture(uid_targets={"#a": "path-a"}), _capture(uid_targets={}))
    assert not missing.matched
    assert missing.diffs[0].dimension == "uid_target"


def test_superset_fails_on_diverging_uid_target():
    base = _capture(uid_targets={"#a": "path-a"})
    cand = _capture(uid_targets={"#a": "path-b"})
    result = compare_superset(base, cand)
    assert not result.matched
    assert result.diffs[0].dimension == "uid_target"


def test_superset_text_is_still_exact():
    assert not compare_superset(_capture(text="a"), _capture(text="a ")).matched


def test_corpus_covers_flags_missing_page():
    base = {"a": _capture("a"), "b": _capture("b")}
    cand = {"a": _capture("a")}
    results = corpus_covers(base, cand)
    assert not corpus_matches(results)
    assert not results["b"].matched


# --------------------------------------------------------------------------- #
# chrome-devtools-mcp structured snapshot (Node baseline node set)
# --------------------------------------------------------------------------- #


def test_nodes_from_snapshot_tree_reads_role_name_and_value_in_document_order() -> None:
    tree = {
        "id": "1_0",
        "role": "RootWebArea",
        "name": "Parity Form Page",
        "url": "file:///x",
        "children": [
            {"id": "1_1", "role": "heading", "name": "Parity Form Page", "level": 1},
            {
                "id": "1_2",
                "role": "form",
                "name": "Sign up",
                "children": [
                    {"id": "1_3", "role": "StaticText", "name": 'Say "hi" now'},
                    {"id": "1_4", "role": "textbox", "name": "Email", "value": "a@b.com"},
                    {"id": "1_5", "role": "spinbutton", "name": "Age", "value": 7},
                ],
            },
            {"id": "1_6", "role": "generic"},
        ],
    }
    assert nodes_from_snapshot_tree(tree) == [
        SnapshotNode("RootWebArea", "Parity Form Page", None),
        SnapshotNode("heading", "Parity Form Page", None),
        SnapshotNode("form", "Sign up", None),
        SnapshotNode("StaticText", 'Say "hi" now', None),
        SnapshotNode("textbox", "Email", "a@b.com"),
        SnapshotNode("spinbutton", "Age", "7"),
        SnapshotNode("generic", "", None),
    ]


def test_nodes_from_snapshot_tree_prints_roles_as_the_text_snapshot_does() -> None:
    # The text snapshot prints the role none as ignored, and a bare value
    # attribute carries no value.
    tree = {"id": "2_0", "role": "none", "name": "", "value": True}
    assert nodes_from_snapshot_tree(tree) == [SnapshotNode("ignored", "", None)]


def test_nodes_from_snapshot_tree_skips_a_node_without_a_uid_but_walks_under_it() -> None:
    tree = {"role": "generic", "children": [{"id": "3_1", "role": "button", "name": "Go"}]}
    assert nodes_from_snapshot_tree(tree) == [SnapshotNode("button", "Go", None)]


def test_nodes_from_snapshot_tree_drops_an_option_value_that_repeats_its_name() -> None:
    # chrome-devtools-mcp fills an option's value from its label, and its
    # text snapshot does not print that one.
    tree = {
        "id": "4_0",
        "role": "listbox",
        "name": "Plan",
        "children": [
            {"id": "4_1", "role": "option", "name": "Standard", "value": "Standard"},
            {"id": "4_2", "role": "option", "name": "Pro", "value": "pro-2"},
            {"id": "4_3", "role": "textbox", "name": "same", "value": "same"},
        ],
    }
    assert nodes_from_snapshot_tree(tree) == [
        SnapshotNode("listbox", "Plan", None),
        SnapshotNode("option", "Standard", None),
        SnapshotNode("option", "Pro", "pro-2"),
        SnapshotNode("textbox", "same", "same"),
    ]


@pytest.mark.parametrize(
    "tree",
    [{}, {"id": "5_0", "role": "RootWebArea", "name": "Parity Form Page"}],
    ids=["empty", "root only"],
)
def test_the_node_engine_refuses_a_snapshot_with_nothing_below_the_root(
    tree: dict[str, object],
) -> None:
    # Such a baseline would let the superset gate pass on a candidate that
    # lost the whole page.
    class BareSession:
        def navigate(self, url: str) -> None:
            pass

        def settle(self) -> None:
            pass

        def take_snapshot_tree(self) -> dict[str, object]:
            return tree

    engine = NodeEngine(BareSession())  # type: ignore[arg-type]
    with pytest.raises(RuntimeError, match="no node below the root"):
        engine.capture(CORPUS[0])
