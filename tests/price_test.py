# Tests for price.py. Plain asserts, no test dependency. Uses the live blend.json's docs table.
# Usage: ~/.cache/humanize/venv/bin/python price_test.py
import itertools
import json
import math
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPTS = os.path.join(HERE, "..", "plugin", "skills", "humanize-ai", "scripts")
sys.path.insert(0, SCRIPTS)
import detect as D  # noqa: E402
import price as P  # noqa: E402

DOCS = P.blend()
PARA = ("The cache keeps one entry for each prompt, and the entry stays until the stock changes, so every page in the "
        "category can share it. Each call writes the list back, and the next page reads the same list without asking the model again.")
DOC = "# Caching\n\n" + "\n\n".join([PARA] * 5) + "\n\n```js\nconst x = 1\n```\n\n" + "\n\n".join([PARA.replace("cache", "store")] * 5) + "\n"


class Stub:
    heldout = None

    def lm(self, flat):
        return {"top1_frac": 0.0}, []


def run(*args):
    return subprocess.run([sys.executable, os.path.join(SCRIPTS, "price.py"), *args], capture_output=True, text=True)


def test_scores_match_detect_section_for_section():
    result = D.analyse_document(DOC, Stub(), genre="docs")
    ev = P.evaluate(DOC, DOCS)
    mine = [round(1 / (1 + math.exp(-s["z"])), 3) for s in ev["sections"]]
    assert result["document"] and mine == [s["ai_probability"] for s in result["sections"]], (mine, result)
    assert P.summary(ev, DOCS)["ai_probability"] == result["ai_probability"]
    assert P.summary(ev, DOCS)["all_sections_human"] == result["all_sections_human"]


def test_readout_lists_what_a_section_over_the_bar_needs():
    out = P.readout(DOC, DOCS)
    assert out["over"], out
    section = out["over"][0]
    assert section["logits_to_go"] > 0
    assert section["one_more_of"] and all("(-" in s for s in section["one_more_of"])
    assert section["one_less_of"] and all("(-" in s for s in section["one_less_of"])


def test_one_less_is_the_exact_change_not_a_share():
    ev = P.evaluate(DOC, DOCS)
    s = ev["counted"][0]
    edited = s["terms"].copy()
    edited[", and"] -= 1
    exact = P.section_logit(+edited, DOCS, ev["ext_rate"]) - s["z"]
    assert abs(P.term_price(s["terms"], DOCS, ev["ext_rate"], s["z"], ", and", -1) - exact) < 1e-12


def write(folder, name, text):
    path = os.path.join(folder, name)
    with open(path, "w") as f:
        f.write(text)
    return path


def test_try_keeps_the_alternative_that_lowers_the_score_and_writes_it():
    sentence = "Each call writes the list back, and the next page reads the same list without asking the model again."
    rest = PARA.replace(sentence, "Each call writes the list back once.")
    doc = "# Caching\n\n" + rest + "\n\n" + sentence + "\n\n" + "\n\n".join([rest] * 3) + "\n"
    worse = "Each call writes the list back, and the next page reads the same list, so no model call is needed, and so on."
    better = "Each call will write the list back to be read by the next page, which will not need to ask the model again."
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", doc)
        edits = write(folder, "edits.txt", f"= {sentence}\n+ {worse}\n+ {better}\n")
        out = os.path.join(folder, "r2.md")
        done = run(cur, "--draft", cur, "--try", edits, "--out", out)
        assert done.returncode == 0, done.stderr
        result = json.loads(done.stdout)
        text = open(out).read()
    assert better in text and worse not in text, result
    assert result["after"]["ai_probability"] < result["before"]["ai_probability"]
    assert result["used"] == [{"edit_line": 1, "alternative": 2, "logits": result["used"][0]["logits"]}]


def test_each_prices_every_alternative_alone_and_changes_nothing():
    sentence = "Each call writes the list back, and the next page reads the same list without asking the model again."
    rest = PARA.replace(sentence, "Each call writes the list back once.")
    doc = "# Caching\n\n" + rest + "\n\n" + sentence + "\n\n" + "\n\n".join([rest] * 3) + "\n"
    worse = "Each call writes the list back, and the next page reads the same list, so no model call is needed, and so on."
    better = "Each call will write the list back to be read by the next page, which will not need to ask the model again."
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", doc)
        edits = write(folder, "edits.txt", f"= {sentence}\n+ {worse}\n+ {better}\n")
        done = run(cur, "--draft", cur, "--genre", "docs", "--each", edits)
        assert done.returncode == 0, done.stderr
        result = json.loads(done.stdout)
        assert open(cur).read() == doc
    rows = {r["alternative"]: r for r in result["alternatives"]}
    assert rows[2]["excess_change"] < 0 < rows[1]["excess_change"], rows
    assert rows[2]["logits_under_bar"] > result["now"]["logits_under_bar"] > rows[1]["logits_under_bar"], result
    z = P.evaluate(doc.replace(sentence, better), DOCS)["counted"][0]["z"]
    assert rows[2]["logits_under_bar"] == round(P.logit(DOCS["threshold_human"]) - z, 2)


def test_try_leaves_the_text_alone_when_nothing_helps():
    sentence = "Each call writes the list back, and the next page reads the same list without asking the model again."
    worse = "Each call writes the list back, and the next page reads the same list, so no model call is needed, and so on."
    rest = PARA.replace(sentence, "Each call writes the list back once.")
    doc = "# Caching\n\n" + rest + "\n\n" + sentence + "\n\n" + "\n\n".join([rest] * 3) + "\n"
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", doc)
        edits = write(folder, "edits.txt", f"= {sentence}\n+ {worse}\n")
        out = os.path.join(folder, "r2.md")
        done = run(cur, "--draft", cur, "--try", edits, "--out", out)
        assert done.returncode == 0, done.stderr
        result = json.loads(done.stdout)
        assert open(out).read() == doc and result["edits_used"] == 0 and result["still_over"], result


def test_text_that_appears_more_than_once_is_refused():
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", DOC)
        edits = write(folder, "edits.txt", f"= {PARA}\n+ {PARA.replace(', and', '. And')}\n")
        done = run(cur, "--draft", cur, "--try", edits, "--out", os.path.join(folder, "r2.md"))
        assert done.returncode != 0 and "5 times" in done.stderr, done.stderr


def test_a_hard_wrapped_sentence_can_be_copied_as_one_line():
    sentence = "Each call writes the list back, and the next page reads the same list without asking the model again."
    wrapped = sentence.replace("and the next page ", "and the next page\n")
    rest = PARA.replace(sentence, "Each call writes the list back once.")
    doc = "# Caching\n\n" + rest + "\n\n" + wrapped + "\n\n" + "\n\n".join([rest] * 3) + "\n"
    better = "Each call will write the list back to be read by the next page, which will not need to ask the model again."
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", doc)
        edits = write(folder, "edits.txt", f"= {sentence}\n+ {better}\n")
        out = os.path.join(folder, "r2.md")
        done = run(cur, "--draft", cur, "--try", edits, "--out", out)
        assert done.returncode == 0, done.stderr
        assert better in open(out).read()


def test_try_refuses_an_alternative_that_touches_code_or_links():
    doc = DOC.replace("Each call writes", "See [the guide](https://example.com/guide) and `cache.get()`. Each call writes", 1)
    for alt in ("See the guide and `cache.get()`.", "See [the guide](https://example.net/x) and `cache.get()`.",
                "See [the guide](https://example.com/guide) and `cache.set()`."):
        with tempfile.TemporaryDirectory() as folder:
            cur = write(folder, "r1.md", doc)
            edits = write(folder, "edits.txt", f"= See [the guide](https://example.com/guide) and `cache.get()`.\n+ {alt}\n")
            done = run(cur, "--draft", cur, "--try", edits, "--out", os.path.join(folder, "r2.md"))
            assert done.returncode != 0 and "a link" in done.stderr, (alt, done.stderr)


def test_two_links_cannot_trade_targets_or_text():
    links = "Run [install](https://a.example/i) first, then [remove](https://b.example/r)."
    doc = DOC.replace("Each call writes", links + " Each call writes", 1)
    swapped = ("Run [install](https://b.example/r) first, then [remove](https://a.example/i).",
               "Run [remove](https://a.example/i) first, then [install](https://b.example/r).")
    for alt in swapped:
        with tempfile.TemporaryDirectory() as folder:
            cur = write(folder, "r1.md", doc)
            edits = write(folder, "edits.txt", f"= {links}\n+ {alt}\n")
            done = run(cur, "--draft", cur, "--genre", "docs", "--each", edits)
            assert done.returncode != 0 and "a link" in done.stderr, (alt, done.stderr)
    # the same links with the same text, in a reworded sentence, are fine
    kept = "You will run [install](https://a.example/i) first, and then [remove](https://b.example/r)."
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", doc)
        edits = write(folder, "edits.txt", f"= {links}\n+ {kept}\n")
        done = run(cur, "--draft", cur, "--genre", "docs", "--each", edits)
        assert done.returncode == 0, done.stderr


def test_an_unchosen_sentence_keeps_its_line_breaks():
    sentence = "Each call writes the list back, and the next page reads the same list without asking the model again."
    wrapped = sentence.replace("and the next page ", "and the next page\n")
    worse = "Each call writes the list back, and the next page reads the same list, so no model call is needed, and so on."
    rest = PARA.replace(sentence, "Each call writes the list back once.")
    doc = "# Caching\n\n" + rest + "\n\n" + wrapped + "\n\n" + "\n\n".join([rest] * 3) + "\n"
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", doc)
        edits = write(folder, "edits.txt", f"= {sentence}\n+ {worse}\n")
        out = os.path.join(folder, "r2.md")
        done = run(cur, "--draft", cur, "--genre", "docs", "--try", edits, "--out", out)
        assert done.returncode == 0, done.stderr
        assert json.loads(done.stdout)["edits_used"] == 0 and open(out).read() == doc


def test_link_credit_goes_when_the_last_markdown_mark_does():
    # links alone don't make text markdown, so dropping the only bold word drops the doc's link credit
    links = " ".join(f"See [part {k}](https://example.com/{k})." for k in range(4))
    doc = links + " The **cache** keeps one entry. " + " ".join([PARA] * 4) + "\n"
    plain = doc.replace("**cache**", "cache")
    assert D.is_markdown(doc) and not D.is_markdown(plain)
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", doc)
        edits = write(folder, "edits.txt", "= The **cache** keeps one entry.\n+ The cache keeps one entry.\n")
        done = run(cur, "--draft", cur, "--genre", "docs", "--each", edits)
        assert done.returncode == 0, done.stderr
        row = json.loads(done.stdout)["alternatives"][0]
    z = max(s["z"] for s in P.evaluate(plain, DOCS)["counted"])
    assert row["logits_under_bar"] == round(P.logit(DOCS["threshold_human"]) - z, 2), (row, z)


def test_a_resplit_cannot_move_a_section_out_of_the_count():
    # paragraphs of 270, 120, 300 and 121 words make sections of 390, 300 and 121; cutting two words from the last
    # re-splits them as 270, 120, 300 and 119, still three counted, with the 119 left out of the score
    words = ((PARA + " ") * 40).split()

    def doc(sizes):
        out, off = [], 0
        for n in sizes:
            out.append(" ".join(words[off:off + n - 1]) + " end.")
            off += n
        return "# Cache\n\n" + "\n\n".join(out) + "\n"
    base, cut = doc([270, 120, 300, 121]), doc([270, 120, 300, 119])
    measure = P.measurer(base, base, DOCS)
    before, after = measure(base), measure(cut)
    assert before["counted"] == after["counted"] == 3 and after["excess"] < before["excess"], (before, after)
    assert not P.allowed(after, before)


def test_try_refuses_an_edit_inside_a_code_block():
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", DOC)
        edits = write(folder, "edits.txt", "= const x = 1\n+ const y = 1\n")
        done = run(cur, "--draft", cur, "--try", edits, "--out", os.path.join(folder, "r2.md"))
        assert done.returncode != 0 and "code block" in done.stderr, done.stderr


def test_try_never_passes_a_section_by_cutting_it_out_of_the_count():
    # 121 words: one more cut and the doc is too short to score, which would look like the best possible pass
    words = (PARA + " " + PARA + " " + PARA).split()[:121]
    doc = "# Caching\n\n" + " ".join(words) + ".\n"
    last = " ".join(words[-8:]) + "."
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", doc)
        edits = write(folder, "edits.txt", f"= {last}\n+ {' '.join(words[-8:-3])}.\n")
        done = run(cur, "--draft", cur, "--try", edits, "--out", os.path.join(folder, "r2.md"))
        assert done.returncode == 0, done.stderr
        result = json.loads(done.stdout)
    assert result["edits_used"] == 0 and result["after"]["sections"] == 1, result


def test_a_section_under_the_bar_but_inside_the_margin_is_still_reported():
    human = ["The cache will be filled the first time a page is shown, and it will be read by the pages that come after it.",
             "To make this work, some of the settings have to be changed by you, which will also be explained in the next part of the guide.",
             "We will try to keep more of the list in memory, but this can be turned off if you just want to save some space."]
    ai = ["Each call writes the list back, and the next page reads the same list without asking the model again.",
          "Every product gets its own key, so no two pages ever share one.",
          "The store keeps one entry per prompt, and the entry stays until the stock changes.",
          "A miss falls back to the default list.", "The key changes when the title does."]
    # every retrain moves a mix's score, so look for one inside the margin rather than fixing it here
    bar = P.logit(DOCS["threshold_human"])
    mixes = ("# Cache\n\n" + " ".join((human * 3)[:h] + list(some) + ai[-1:]) + "\n"
             for h in range(7) for k in range(len(ai)) for some in itertools.combinations(ai[:-1], k))
    # the middle of the margin, so the small edit below can't push it out either side
    scored = [(abs(s["z"] - (bar - P.MARGIN / 2)), d) for d in mixes for s in P.evaluate(d, DOCS)["counted"][:1]
              if bar - P.MARGIN < s["z"] < bar]
    doc = min(scored)[1] if scored else None
    assert doc, "no mix of these sentences lands inside the margin under this blend; add sentences to the lists"
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", doc)
        edits = write(folder, "edits.txt", f"= {ai[-1]}\n+ {ai[-1].replace('does', 'changes')}\n")
        done = run(cur, "--draft", cur, "--genre", "docs", "--try", edits, "--out", os.path.join(folder, "r2.md"))
        result = json.loads(done.stdout)
    assert result["after"]["ai_probability"] < DOCS["threshold_human"] and result["still_over"], result


def test_a_one_section_doc_is_scored_as_detect_scores_it():
    # one paragraph over 300 words, which doc_sections re-splits and strips list markers from
    para = " ".join([PARA] * 7) + " It works for most pages. - Not for the cart, which never shares a list. 1. Then the next one."
    doc = "# Caching\n\n" + para + "\n"
    result = D.analyse_document(doc, Stub(), genre="docs")
    assert not result.get("document"), result
    # the logit, since a probability near 1 rounds two different scores to the same 0.999
    assert round(P.evaluate(doc, DOCS)["counted"][0]["z"], 3) == result["signals"]["ngram"]


def test_prose_is_refused_and_both_is_warned():
    with tempfile.TemporaryDirectory() as folder:
        prose = write(folder, "post.txt", " ".join([PARA] * 3))
        done = run(prose)
        assert done.returncode != 0 and "prose" in done.stderr, done.stderr
        both = write(folder, "post.md", "# Caching\n\n" + "\n\n".join([PARA] * 3) + "\n")
        assert "genre both" in json.loads(run(both).stdout)["warning"]
        assert "warning" not in json.loads(run(both, "--genre", "docs").stdout)


def test_try_never_pushes_length_out_of_bounds():
    sentence = "Each call writes the list back once."
    doc = "# Caching\n\n" + "\n\n".join([PARA] * 4) + "\n\n" + sentence + "\n"
    padded = sentence[:-1] + " " + " ".join(["and it will also be read again by the next page that will need it"] * 12) + "."
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", doc)
        edits = write(folder, "edits.txt", f"= {sentence}\n+ {padded}\n")
        done = run(cur, "--draft", cur, "--try", edits, "--out", os.path.join(folder, "r2.md"))
        assert done.returncode == 0, done.stderr
        result = json.loads(done.stdout)
    assert result["edits_used"] == 0 and result["length_ratio"] == 1.0, result


def test_overlapping_groups_are_refused():
    with tempfile.TemporaryDirectory() as folder:
        cur = write(folder, "r1.md", "# A\n\nOne two three four five. Six seven eight.\n")
        edits = write(folder, "edits.txt", "= One two three\n+ One 2 three\n\n= three four five\n+ three 4 five\n")
        done = run(cur, "--draft", cur, "--try", edits, "--out", os.path.join(folder, "r2.md"))
        assert done.returncode != 0 and "overlap" in done.stderr, done.stderr


def test_term_drift_is_what_voice_drift_computes():
    closed = DOCS["ngram"]["closed"]
    other = DOC.replace(", and", ". It").replace(", so", ". So")
    terms = lambda t: D.voice_terms(D.canon(D.prepare(t)), closed)  # noqa: E731
    assert D.term_drift(terms(DOC), terms(other)) == D.voice_drift(DOC, other, closed)


def main():
    tests = [v for k, v in sorted(globals().items()) if k.startswith("test_")]
    failed = 0
    for test in tests:
        try:
            test()
            print(f"  ok   {test.__name__}")
        except Exception as exc:
            failed += 1
            print(f"  FAIL {test.__name__}: {exc}")
    print(f"\n{len(tests) - failed}/{len(tests)} passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
