# Tests for paired_docs.py's paired mode: it never writes over the briefs or the docs gh-paired was made from.
# Usage: ~/.cache/humanize/venv/bin/python paired_docs_test.py
import json
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "paired_docs.py")
PROSE = " ".join(["The page explains how the setting works and what it changes for the next build."] * 20)


def data_dir(tmp):
    os.makedirs(os.path.join(tmp, "github"))
    os.makedirs(os.path.join(tmp, "round"))
    docs = [{"repo": "a/a", "path": "docs/long.md", "doc_type": "guide", "text": "# Long\n\n" + PROSE},
            {"repo": "a/a", "path": "docs/short.md", "doc_type": "guide", "text": "# Short\n\nA few words only."}]
    with open(os.path.join(tmp, "github", "ban-train.jsonl"), "w") as f:
        f.writelines(json.dumps(d) + "\n" for d in docs)
    with open(os.path.join(tmp, "github", "paired.jsonl"), "w") as f:
        f.write(json.dumps({"repo": "old/r", "text": "kept"}) + "\n")
    with open(os.path.join(tmp, "round", "briefs-0.json"), "w") as f:
        json.dump([{"id": 0, "project": "old/r", "path": "README.md", "doc_type": "readme", "outline": []}], f)
    return tmp


def run(*args):
    return subprocess.run([sys.executable, SCRIPT, *args], capture_output=True, text=True)


def output(tmp):
    path = os.path.join(tmp, "out.json")
    with open(path, "w") as f:
        json.dump({"result": [{"batch": 0, "model": "haiku", "docs": [{"id": 0, "text": "# Doc\n\nWritten."}]}]}, f)
    return path


def test_paired_briefs_keep_their_own_names_and_say_what_they_skipped():
    with tempfile.TemporaryDirectory() as tmp:
        data_dir(tmp)
        done = run("briefs", tmp, "1", "14", "--pair", "ban-train.jsonl")
        assert done.returncode == 0, done.stderr
        assert "1 under 200 words with none" in done.stdout, done.stdout
        assert [b["path"] for b in json.load(open(os.path.join(tmp, "round", "briefs-ban-train-0.json")))] == ["docs/long.md"]
        assert json.load(open(os.path.join(tmp, "round", "briefs-0.json")))[0]["project"] == "old/r"


def test_a_paired_import_needs_both_flags():
    # either flag alone would write over paired.jsonl or label the docs from the wrong briefs
    for flags in (["--pair", "ban-train.jsonl"], ["--to", "paired-ban.jsonl"]):
        with tempfile.TemporaryDirectory() as tmp:
            data_dir(tmp)
            assert run("briefs", tmp, "1", "14", "--pair", "ban-train.jsonl").returncode == 0
            done = run("import", tmp, output(tmp), *flags)
            assert done.returncode != 0, flags
            assert open(os.path.join(tmp, "github", "paired.jsonl")).read().count("kept") == 1, flags
            assert not os.path.exists(os.path.join(tmp, "github", "paired-ban.jsonl")), flags


def test_a_paired_import_labels_each_doc_from_its_own_brief():
    with tempfile.TemporaryDirectory() as tmp:
        data_dir(tmp)
        assert run("briefs", tmp, "1", "14", "--pair", "ban-train.jsonl").returncode == 0
        done = run("import", tmp, output(tmp), "--pair", "ban-train.jsonl", "--to", "paired-ban.jsonl")
        assert done.returncode == 0, done.stderr
        rows = [json.loads(line) for line in open(os.path.join(tmp, "github", "paired-ban.jsonl"))]
        assert [(r["repo"], r["path"], r["tool"]) for r in rows] == [("a/a", "docs/long.md", "claude-haiku")], rows
        assert open(os.path.join(tmp, "github", "paired.jsonl")).read().count("kept") == 1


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
