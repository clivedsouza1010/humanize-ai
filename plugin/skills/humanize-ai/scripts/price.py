# Prices docs edits exactly against the docs detector, and picks the fewest sentence rewrites that bring
# every section under the bar. Docs only: their score is function words, so it's computed here without the models.
# Usage:
#   price.py rN.txt --draft r0.txt --genre docs                                  what each section over the bar needs
#   price.py rN.txt --draft r0.txt --genre docs --try edits.txt --out rN+1.txt   keep the alternatives that get it there
#   price.py rN.txt --draft r0.txt --genre docs --each fixes.txt                 what each one would do on its own
import argparse
import collections
import heapq
import json
import math
import re
import sys

import detect as D

MARGIN = 0.3
LENGTH = (0.85, 1.15)
MAX_DRIFT = 0.22


def logit(p):
    return math.log(p / (1 - p))


def blend():
    docs = D.load_blends("docs").get("docs")
    if not docs or "ngram" not in docs:
        sys.exit("blend.json has no docs ngram table, so there is nothing to price against")
    return docs


def readable(term):
    return term.replace("<s>", "(sentence start)").replace("#", "(name)").replace("_", "...")


def section_logit(terms, docs, ext_rate):
    return logit(D.blend_prob({"ngram": D.voice_score(terms, docs["ngram"]), "ext_rate": ext_rate}, docs))


def evaluate(markdown, docs):
    return evaluate_prose(D.prepare(markdown), D.external_link_rate(markdown), docs)


def evaluate_prose(prose, ext_rate, docs):
    # the same sections, word counts and counted rule as detect.analyse_document; known text needs the models, so it isn't checked
    if (total := len(D.WORD.findall(prose))) < D.MIN_DOC_WORDS:
        return {"sections": [], "counted": [], "uncounted_words": total, "ext_rate": ext_rate}
    sections = []
    chunks = D.doc_sections(prose)
    # detect.py scores a one-section doc as the whole prose, not as doc_sections' re-split copy of it
    for i, text in enumerate(chunks if len(chunks) > 1 else [prose]):
        flat = D.canon(text)
        terms = D.voice_terms(flat, docs["ngram"]["closed"])
        words = len(D.WORD.findall(flat))
        sections.append({"i": i, "text": text, "flat": flat, "terms": terms, "words": words,
                         "z": section_logit(terms, docs, ext_rate)})
    scored = [s for s in sections if s["words"] >= D.MIN_VERDICT_WORDS]
    counted = [s for s in scored if s["words"] >= D.MIN_DOC_WORDS] or scored
    return {"sections": sections, "counted": counted, "ext_rate": ext_rate,
            "uncounted_words": sum(s["words"] for s in sections if all(s is not c for c in counted))}


def summary(ev, docs):
    bar = docs["threshold_human"]
    probs = [1 / (1 + math.exp(-s["z"])) for s in ev["counted"]]
    return {"ai_probability": round(max(probs), 3) if probs else None,
            "sections_over_bar": sum(p >= bar for p in probs), "sections": len(probs),
            # detect.py only sets this for a doc it splits into sections
            "all_sections_human": bool(probs) and all(p < bar for p in probs) if len(ev["sections"]) > 1 else None}


def term_price(terms, docs, ext_rate, z, term, change):
    # the exact change in the section's logit from one more (change=1) or one fewer (change=-1) of a term
    edited = terms.copy()
    edited[term] += change
    return section_logit(+edited, docs, ext_rate) - z


def writable(term):
    # a pattern a writer can act on: it names at least one real word, not only markers
    return any(p not in ("<s>", "_", "#", ",", ";", ":", "(") for p in term.split()) or term in ("(", "_ (")


def readout(markdown, docs, top=10):
    ev = evaluate(markdown, docs)
    target = logit(docs["threshold_human"]) - MARGIN
    weights = docs["ngram"]["weights"]
    out = summary(ev, docs) | {"bar": round(docs["threshold_human"], 3), "margin_logits": MARGIN, "over": []}
    for s in ev["counted"]:
        if s["z"] <= target:
            continue
        sentences = D.split_sentences(s["text"])
        leans = []
        for k, sentence in enumerate(sentences):
            rest = " ".join(sentences[:k] + sentences[k + 1:])
            without = section_logit(D.voice_terms(D.canon(rest), docs["ngram"]["closed"]), docs, ev["ext_rate"])
            # how much lower the section would score without this sentence: what it adds toward AI
            leans.append((s["z"] - without, sentence))
        leans.sort(reverse=True)
        missing = sorted((term_price(s["terms"], docs, ev["ext_rate"], s["z"], t, 1), t)
                         for t, w in weights.items() if w < 0 and writable(t))
        present = sorted((term_price(s["terms"], docs, ev["ext_rate"], s["z"], t, -1), t, n)
                         for t, n in s["terms"].items() if weights.get(t, 0) > 0 and writable(t))
        out["over"].append({
            "section": s["i"], "starts": " ".join(s["text"].split()[:12]), "ends": " ".join(s["text"].split()[-12:]),
            "words": s["words"], "ai_probability": round(1 / (1 + math.exp(-s["z"])), 3),
            "over_bar": s["z"] >= logit(docs["threshold_human"]), "logits_to_go": round(s["z"] - target, 2),
            "sentences_leaning_ai": [{"text": t, "adds": round(d, 2)} for d, t in leans if d > 0],
            "sentence_count": len(leans),
            "one_more_of": [f"{readable(t)} ({d:+.2f})" for d, t in missing[:top]],
            "one_less_of": [f"{readable(t)} x{n} ({d:+.2f})" for d, t, n in present[:top] if d < 0],
        })
    return out


def parse_edits(path):
    # '= ' gives text exactly as it stands in the file, each '+ ' after it an alternative; a blank line ends a group
    groups, current = [], None
    for n, line in enumerate(open(path, encoding="utf-8").read().splitlines(), 1):
        if line.startswith("= "):
            current = {"line": n, "old": line[2:], "alts": []}
            groups.append(current)
        elif line.startswith("+ ") and current is not None and line[2:].strip():
            current["alts"].append(line[2:])
        elif line.strip():
            sys.exit(f"{path}:{n}: expected '= ' or '+ ' at the start of the line")
    return [g for g in groups if g["alts"]]


def fixed_parts(markdown):
    # what a rewrite must leave alone: code blocks, inline code, and each link's text with where it points,
    # so two links can't trade targets
    parts = collections.Counter(D.code_blocks(markdown))
    for token in D.parse_md(D.site_free(markdown)):
        href, words = None, []
        for kid in token.children or []:
            if kid.type == "code_inline":
                parts[("code", kid.content)] += 1
            if kid.type == "image":
                parts[("image", kid.content, kid.attrGet("src") or "")] += 1
            elif kid.type == "link_open":
                href, words = kid.attrGet("href") or "", []
            elif kid.type == "link_close" and href is not None:
                parts[("link", " ".join("".join(words).split()), href)] += 1
                href = None
            elif href is not None:
                words.append(" " if kid.type in ("softbreak", "hardbreak") else kid.content)
    return parts


def locate(markdown, groups):
    problems, spans = [], []
    fixed = fixed_parts(markdown)
    for g in groups:
        # a line break in the file matches a space in the edit, so hard-wrapped sentences can be copied
        found = list(re.finditer(r"\s+".join(map(re.escape, g["old"].split())), markdown))
        if len(found) != 1:
            problems.append(f"line {g['line']}: the '= ' text is in the file {len(found)} times, not once: {g['old'][:60]}")
            continue
        start, end = found[0].span()
        # checked on the whole doc, once per alternative, so the search never has to
        for alt in g["alts"]:
            if fixed_parts(markdown[:start] + alt + markdown[end:]) != fixed:
                problems.append(f"line {g['line']}: an alternative changes a code block, inline code, or a link's text or target: {alt[:60]}")
        spans.append((start, end, g))
    spans.sort(key=lambda s: s[0])
    for (_, end, a), (start, _, b) in zip(spans, spans[1:]):
        if start < end:
            problems.append(f"lines {a['line']} and {b['line']}: the two '= ' texts overlap")
    if problems:
        sys.exit("\n".join(problems))
    return spans


def splice(markdown, spans, chosen):
    parts, last = [], 0
    for k, (start, end, g) in enumerate(spans):
        parts += [markdown[last:start], g["alts"][chosen[k]] if k in chosen else markdown[start:end]]
        last = end
    return "".join(parts + [markdown[last:]])


def measurer(markdown, draft, docs):
    bar = logit(docs["threshold_human"])
    draft_prose = D.prepare(draft)
    draft_words = max(len(D.WORD.findall(draft_prose)), 1)
    closed = docs["ngram"]["closed"]
    draft_terms = D.voice_terms(D.canon(draft_prose), closed)
    def measure(text):
        prose = D.prepare(text)
        # by the detector's rule: an edit that drops the doc's only markdown mark also drops its link credit
        ev = evaluate_prose(prose, D.external_link_rate(text), docs)
        zs = [s["z"] for s in ev["counted"]]
        ratio = len(D.WORD.findall(prose)) / draft_words
        drift = D.term_drift(draft_terms, D.voice_terms(D.canon(prose), closed))
        return {"excess": sum(max(0.0, z - bar + MARGIN) for z in zs), "worst": max(zs, default=None),
                "counted": len(zs), "uncounted_words": ev["uncounted_words"], "length_ratio": ratio, "voice_drift": drift,
                # out of bounds counts as the distance outside them, so a text already outside can still move back in
                "length_off": max(0.0, LENGTH[0] - ratio, ratio - LENGTH[1]), "drift_off": max(0.0, drift - MAX_DRIFT)}
    return measure


def allowed(m, base):
    # no swap may break a pass rule the current text keeps, or push one it already breaks further out,
    # and none may pass a section by moving its words out of the count: a re-split can leave a section
    # under 120 words with the number of counted sections unchanged
    return (m["counted"] >= base["counted"] and m["uncounted_words"] <= base["uncounted_words"]
            and all(m[k] <= base[k] + 1e-9 for k in ("length_off", "drift_off")))


def each(markdown, draft, groups, docs):
    # every alternative alone against the current text: what an editor's fix costs, or why --try passed one over
    spans, measure = locate(markdown, groups), measurer(markdown, draft, docs)
    bar, now = logit(docs["threshold_human"]), measure(markdown)
    rows = []
    for k, (_, _, g) in enumerate(spans):
        for a, alt in enumerate(g["alts"]):
            m = measure(splice(markdown, spans, {k: a}))
            fits = m["counted"] >= 1 and not m["length_off"] and not m["drift_off"]
            rows.append({"edit_line": g["line"], "alternative": a + 1, "starts": " ".join(alt.split()[:8]),
                         "excess_change": round(m["excess"] - now["excess"], 2),
                         "worst_section": round(1 / (1 + math.exp(-m["worst"])), 3) if m["worst"] is not None else None,
                         "logits_under_bar": round(bar - m["worst"], 2) if m["worst"] is not None else None,
                         "passes": fits and m["worst"] is not None and m["worst"] < bar,
                         "length_ratio": round(m["length_ratio"], 3), "voice_drift": round(m["voice_drift"], 3),
                         "try_would_refuse": not allowed(m, now)})
    return {"now": {"worst_section": round(1 / (1 + math.exp(-now["worst"])), 3) if now["worst"] is not None else None,
                    "logits_under_bar": round(bar - now["worst"], 2) if now["worst"] is not None else None,
                    "length_ratio": round(now["length_ratio"], 3), "voice_drift": round(now["voice_drift"], 3)},
            "alternatives": rows}


def search(markdown, draft, groups, docs):
    spans, measure = locate(markdown, groups), measurer(markdown, draft, docs)
    chosen = {}
    current = measure(markdown)
    # lazy greedy: a swap's gain rarely grows when other swaps land, so re-measure only the one on top
    heap = []
    for k, (_, _, g) in enumerate(spans):
        for a in range(len(g["alts"])):
            m = measure(splice(markdown, spans, {k: a}))
            if allowed(m, current):
                heapq.heappush(heap, (m["excess"] - current["excess"], k, a))
    log = []
    while heap and current["excess"] > 0:
        stale, k, a = heapq.heappop(heap)
        if k in chosen:
            continue
        m = measure(splice(markdown, spans, chosen | {k: a}))
        gain = m["excess"] - current["excess"]
        if gain >= 0 or not allowed(m, current):
            continue
        if heap and gain > heap[0][0] + 1e-9:
            heapq.heappush(heap, (gain, k, a))
            continue
        chosen[k] = a
        current = m
        log.append({"edit_line": spans[k][2]["line"], "alternative": a + 1, "logits": round(gain, 2)})
    return splice(markdown, spans, chosen), log, len(spans)


def main():
    parser = argparse.ArgumentParser(description="price docs edits exactly against the docs detector")
    parser.add_argument("file", help="the current round")
    parser.add_argument("--draft", help="the original draft, for the length, drift, code and link rules")
    parser.add_argument("--try", dest="edits", metavar="EDITS", help="alternatives to choose from, in '= ' / '+ ' groups")
    parser.add_argument("--out", help="with --try, where to write the chosen version")
    parser.add_argument("--each", metavar="EDITS", help="price every alternative on its own, without choosing any")
    parser.add_argument("--genre", choices=["auto", "docs", "both", "prose"], default="auto",
                        help="the genre step 1 gave the draft; a round file has lost the name that may have set it")
    args = parser.parse_args()
    docs = blend()
    markdown = open(args.file, encoding="utf-8").read()
    genre = D.pick_genre(markdown, args.genre, args.file)
    if genre == "prose":
        sys.exit("this scores as prose, which the docs detector doesn't judge: price.py has nothing to price")
    warning = {"warning": "genre both: this prices only the docs half; check the prose half with detect.py"} if genre == "both" else {}
    if not (args.edits or args.each):
        print(json.dumps(warning | readout(markdown, docs), indent=2))
        return
    if not args.draft:
        sys.exit("--try and --each need --draft")
    draft = open(args.draft, encoding="utf-8").read()
    if args.each:
        print(json.dumps(warning | each(markdown, draft, parse_edits(args.each), docs), indent=2))
        return
    if not args.out:
        sys.exit("--try needs --out")
    groups = parse_edits(args.edits)
    text, log, offered = search(markdown, draft, groups, docs)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(text)
    before, after = summary(evaluate(markdown, docs), docs), summary(evaluate(text, docs), docs)
    result = warning | {"before": before, "after": after, "edits_offered": offered, "alternatives_offered": sum(len(g["alts"]) for g in groups),
                        "edits_used": len(log), "used": log} | D.compare(draft, text)
    # over the bar, or under it by less than the margin
    if over := readout(text, docs)["over"]:
        result["still_over"] = [{k: v for k, v in s.items() if k in ("section", "starts", "logits_to_go")} for s in over]
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
