"""The command line: the format from ``-o``, ``--style``, ``--set``,
``--locale``, ``--strict``, ``--final``, ``--answers``, ``--print-style`` and
``--list-styles``, their exit codes, and the diagnostics on standard error. How
output is encoded and written is in test_cli_io.py."""
from __future__ import annotations

from pathlib import Path

import pytest
from conftest import DOCUMENTS, FEATURES

import legaldown_render.cli as cli
from legaldown_render import StyleError
from legaldown_render.cli import main


def test_render_to_file_infers_the_format(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "out.txt"
    assert main([FEATURES, "-o", str(out)]) == 0
    assert out.read_text(encoding="utf-8").startswith("Services Agreement")
    err = capsys.readouterr().err
    assert "[party-unknown]" in err
    # A validator finding names its line, as the validator's CLI prints it.
    assert f"{FEATURES}:100: warning: [raw-html]" in err


def test_style_set_and_locale(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([FEATURES, "-f", "text", "-q", "--style", "outline", "--set", "enumeration.enabled=false",
                 "--locale", "en-GB"]) == 0
    output = capsys.readouterr().out
    assert "II. Services" in output
    assert "1 July 2026" in output


def test_a_locale_of_another_language_than_the_documents_is_not_used(capsys: pytest.CaptureFixture[str]) -> None:
    # §10.1: the words of a value are in the document's language, whatever locale is asked for.
    assert main([FEATURES, "-f", "text", "--locale", "cs-CZ"]) == 0
    captured = capsys.readouterr()
    assert "July 1, 2026" in captured.out
    assert "warning: [render-locale-fallback]" in captured.err


def test_bad_setting_exits_2(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([FEATURES, "--set", "numbring.scheme=none"]) == 2
    assert "did you mean 'numbering'" in capsys.readouterr().err


def test_strict_exits_1(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([FEATURES, "--strict"]) == 1
    assert "refused" in capsys.readouterr().err


def test_final_exits_1_on_an_error(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    template = str(DOCUMENTS / "template.lgd")
    out = tmp_path / "out.html"
    assert main([template, "--final", "-o", str(out)]) == 1
    assert not out.exists()
    assert "template-construct-present" in capsys.readouterr().err


def test_answers_file(capsys: pytest.CaptureFixture[str], tmp_path: Path) -> None:
    template = str(DOCUMENTS / "template.lgd")
    answers = tmp_path / "answers.yaml"
    answers.write_text("client-name: Beta Ltd\nfee: 5000.00 EUR\nnon-solicit: false\nforum: courts\n", encoding="utf-8")
    assert main([template, "--answers", str(answers), "-f", "text", "-q"]) == 0
    output = capsys.readouterr().out
    assert "Disputes are resolved by the courts." in output and "arbitration" not in output

    answers.write_text("forum: mediation\n", encoding="utf-8")
    assert main([template, "--answers", str(answers), "-f", "text"]) == 1
    assert "answer-invalid" in capsys.readouterr().err


@pytest.mark.parametrize(("content", "message"), [
    (None, "cannot read"),
    ("- a list\n", "answers.yaml, line 1: it is not a map of fields"),
    ("a: \"open\n", "cannot read the answers"),
])
def test_unreadable_answers_exit_1(capsys: pytest.CaptureFixture[str], tmp_path: Path, content: str | None,
                                   message: str) -> None:
    answers = tmp_path / "answers.yaml"
    if content is not None:
        answers.write_text(content, encoding="utf-8")
    assert main([str(DOCUMENTS / "template.lgd"), "--answers", str(answers)]) == 1
    assert message in capsys.readouterr().err


def test_print_and_list_styles(capsys: pytest.CaptureFixture[str]) -> None:
    assert main(["--print-style", "--style", "continental", "--set", "locale=de"]) == 0
    printed = capsys.readouterr().out
    assert "name: continental" in printed
    assert "locale: de" in printed
    assert main(["--list-styles"]) == 0
    assert "default" in capsys.readouterr().out.split()


def test_set_keeps_text_values_as_written(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([FEATURES, "-f", "text", "-q", "--set", "placeholders.blank=[__]",
                 "--set", "references.format=§ {designation}"]) == 0
    assert "under Section § 2.1." in capsys.readouterr().out


def test_quote_bounded_literal_setting_is_kept(capsys: pytest.CaptureFixture[str]) -> None:
    assert main([FEATURES, "-f", "text", "-q", "--set", 'references.format="§" {designation} "x"']) == 0
    assert 'under Section "§" 2.1 "x".' in capsys.readouterr().out


def test_set_style_error_is_shown_by_argparse(monkeypatch: pytest.MonkeyPatch,
                                              capsys: pytest.CaptureFixture[str]) -> None:
    def refuse(key: str, text: str) -> object:
        raise StyleError("overrides", [f"{key}: the value is no good"])

    monkeypatch.setattr(cli, "parse_override", refuse)
    with pytest.raises(SystemExit) as exit_info:
        main([FEATURES, "--set", "numbering.scheme=oops"])
    assert exit_info.value.code == 2
    err = capsys.readouterr().err
    assert "numbering.scheme: the value is no good" in err
    assert "--set" in err


def test_a_finding_about_an_answer_names_the_answers_file_as_given(
        capsys: pytest.CaptureFixture[str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    for name, content in (("docs/t.lgd", "---\ntitle: T\nquestions:\n  q:\n    type: boolean\n---\n\n# A\n\nx {when=q}\n"),
                          ("ans/wrong.yaml", "q: maybe\n"), ("ans/none.yaml", "")):
        (tmp_path / name).parent.mkdir(exist_ok=True)
        (tmp_path / name).write_text(content, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    assert main(["docs/t.lgd", "--answers", "ans/wrong.yaml"]) == 1
    assert capsys.readouterr().err.startswith(f"{Path('ans/wrong.yaml')}:1: error: [answer-invalid]")
    assert main(["docs/t.lgd", "--answers", "ans/none.yaml"]) == 1
    assert "docs" in capsys.readouterr().err.split("[answer-missing]")[0]
