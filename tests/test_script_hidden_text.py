"""Text in comments and strings is not code, and a help block has an owner (#716)."""

from __future__ import annotations

import time

import pytest

from openkb.script_pages import PAGE_CHARS, split_pages
from openkb.script_text import scan


def _scan(code: str, suffix: str):
    definitions, comments = scan(code, suffix)
    return [d.name for d in definitions], [(c.line, c.owner) for c in comments]


def test_a_help_block_above_a_function_belongs_to_it():
    code = "<#\n.SYNOPSIS\n  Stops the server.\n#>\nfunction Stop-Server {\n}\n"
    assert _scan(code, ".ps1") == (["Stop-Server"], [(1, "Stop-Server")])
    assert scan(code, ".ps1")[0][0].start == 1


def test_text_in_a_help_block_is_not_a_function():
    code = (
        "function A {\n}\n<#\n  Use it as a\n  function instead of this one.\n#>\nfunction B {\n}\n"
    )
    assert _scan(code, ".ps1") == (["A", "B"], [(3, "B")])


@pytest.mark.parametrize(
    ("code", "owners"),
    [
        # above, between other comment lines
        ("# one\n\n<# help #>\n# two\nfunction F {\n}\n", [(1, ""), (3, "F"), (4, "F")]),
        # two blocks above
        ("<# a #>\n<#\nb\n#>\nfunction F {\n}\n", [(1, "F"), (2, "F")]),
        # first in the body
        ("function F {\n  <#\n  help\n  #>\n  param()\n}\n<# other #>\n", [(2, "F"), (7, "")]),
        # last in the body, with a brace at the margin
        ("function F {\n  <#\n}\n  #>\n  # mine\n}\n", [(2, "F"), (5, "F")]),
        # the help of the file, apart from the function
        ("<# file #>\n\nfunction F {\n}\n", [(1, "")]),
        # a comment after code does not start a block above
        ("$x = 1 <# note\n#>\nfunction F {\n}\n", []),
    ],
)
def test_help_blocks_in_each_position(code, owners):
    assert _scan(code, ".ps1") == (["F"], owners)


@pytest.mark.parametrize(
    "code",
    [
        '$x = @"\nfunction fake\n"@\nfunction F {\n}\n',
        "$x = @'\nit's\nfunction fake\n'@\nfunction F {\n}\n",
        "$x = 'a\nfunction fake\n'\nfunction F {\n}\n",
        '$x = "a `" b\nfunction fake\n"\nfunction F {\n}\n',
        "$x = 1 <# note\nfunction fake\n#>\nfunction F {\n}\n",
        "<#\nfunction fake\n",  # never closed: the rest is a comment
    ],
)
def test_powershell_strings_and_comments_hide_definitions(code):
    assert "fake" not in _scan(code, ".ps1")[0]


@pytest.mark.parametrize(
    "code",
    [
        "cat <<EOF\nfunction fake\nfake() {\nEOF\nF() { :; }\n",
        "cat <<-'END' >x # c\n\tfake() {\n\tEND\nF() { :; }\n",
        'cat <<A <<"B"\nfake() {\nA\nfake() {\nB\nF() { :; }\n',
        'x="$(cat <<EOF\nfake() {\nEOF\n)"\nF() { :; }\n',
        "x='\nfake() {\n'\nF() { :; }\n",
        'x="it\'s\nfake() {\n"\nF() { :; }\n',
        "x=$'it\\'s\nfake() {\n'\nF() { :; }\n",
    ],
)
def test_shell_here_documents_and_strings_hide_definitions(code):
    assert _scan(code, ".sh")[0] == ["F"]


@pytest.mark.parametrize(
    ("suffix", "code"),
    [
        # quotes, "<<" and "#" that open nothing
        (".sh", "# don't\nx=\"$(sed \"s/'//g\" f)\"\nF() { :; }\necho 'x'\n"),
        (".sh", 'echo "${#a} $# a#b \\" $((1 << n))" <<<word\nF() { :; }\n'),
        (".sh", "y=$((x << shift))\nF() { :; }\n"),
        (".sh", "echo don\\'t\nF() { :; }\necho '\n'\n"),
        (".ps1", "# don't\n$x = \"$($y.Replace(\"'\", ''))\"\nfunction F {\n}\n'z'\n"),
        (".ps1", "$a = 'C:\\'; $b = \"<#\"\nfunction F {\n}\n# #>\n"),
        # a quote that is never closed hides nothing
        (".sh", 'echo "oops\nF() { :; }\n'),
        (".sh", "echo $'oops\nF() { :; }\n"),
        (".ps1", "$x = 'oops\nfunction F {\n}\n"),
    ],
)
def test_the_code_after_a_quote_is_still_read(suffix, code):
    assert _scan(code, suffix)[0] == ["F"]


@pytest.mark.parametrize(
    "code",
    [
        "x = '''\nclass fake:\n'''\ndef F():\n    print 'x\n",
        '"""\ndef fake():\n"""\ndef F():\n    print \'x\n',
        '# don\'t """\ndef F():\n    print \'x\n',
    ],
)
def test_python_read_by_line_skips_strings(code):
    assert _scan(code, ".py")[0] == ["F"]


@pytest.mark.parametrize(
    ("suffix", "code"),
    [
        (".py", 'def F():\n    x = """\ntext\n"""\n    # mine\n'),
        (".sh", "F() {\n  cat <<EOF\n}\nEOF\n  # mine\n}\n"),
        (".ps1", 'function F {\n  $x = @"\n}\n"@\n  # mine\n}\n'),
    ],
)
def test_text_at_the_margin_does_not_end_a_function(suffix, code):
    assert [owner for _, owner in _scan(code, suffix)[1]] == ["F"]


@pytest.mark.parametrize(
    ("suffix", "piece"),
    [
        (".ps1", "<#\n"),
        (".ps1", "<##>"),
        (".ps1", '@"\n'),
        (".ps1", '"$('),
        (".sh", "cat <<X\n"),
        (".sh", "$'\\'"),
        (".sh", '"$( "\\'),
        (".py", '"""\n\\"""'),
        (".py", "'a\\"),
    ],
)
def test_a_long_broken_script_is_read_in_linear_time(suffix, piece):
    code = piece * (300_000 // len(piece))
    started = time.monotonic()
    scan(code, suffix)
    assert time.monotonic() - started < 20


@pytest.mark.parametrize(
    "code",
    [
        "'a\\" * 25_000,  # an unclosed quote: 55 s with the tokenizer of Python 3.11
        " x=" + " " * 60_000 + "$\n",  # an error after many spaces: the same
        " " + "def a;" * 100_000,  # very many definitions in one indented line
    ],
    ids=["quote", "spaces", "definitions"],
)
def test_a_python_file_cannot_hold_the_reader(code):
    started = time.monotonic()
    scan(code, ".py")
    assert time.monotonic() - started < 20


@pytest.mark.parametrize(
    ("suffix", "code"),
    [
        (".ps1", "function f {\n" * 40_000),  # no function ends
        (".sh", "f() {\n" * 40_000),
        (".py", "def f(\n" * 40_000),
        (".bat", ":f\n" * 40_000),
        (".ps1", "function f {}\n" * 30_000 + "x\n# c\n" * 30_000),  # comments after them
        (".sh", "::()\n" * 30_000),  # names that look like comments
        (".sh", "# a line of one long comment block\n" * 200_000),
    ],
    ids=["ps1", "sh", "py", "bat", "owners", "walk-up", "comment-block"],
)
def test_very_many_functions_and_comments_are_read_in_one_pass(suffix, code):
    started = time.monotonic()
    scan(code, suffix)
    assert time.monotonic() - started < 20


@pytest.mark.parametrize(
    "code",
    [
        'x="$(case $1 in\na) echo "b\nfake() {\n" ;;\nesac)"\nF() { :; }\n',
        "x=\"$(case $1 in\na) echo '\"' ;;\nesac)\"\nF() { :; }\necho '\"'\n",
        'x="$( (case $1 in a|b) echo "c\nfake() {\n";; (d) ;; esac) )"\nF() { :; }\n',
        # "in" on the next line
        'x="$(case $1\n  in\na) echo "b\nfake() {\n" ;;\nesac)"\nF() { :; }\n',
        # "case" and "esac" as plain words change nothing
        'x="$(echo the case is in)"\ny="a\nfake() {\n"\nF() { :; }\n',
        'x="$(case $1 in\na) echo esac "b\nfake() {\n" ;;\nesac)"\nF() { :; }\n',
    ],
)
def test_case_inside_a_substitution_in_quotes(code):
    assert _scan(code, ".sh")[0] == ["F"]


@pytest.mark.parametrize(
    ("suffix", "code"),
    [
        (".py", 'x = """\n# text\n"""\n# mine\n'),
        (".py", "x = '''\n# text\n'''\n# mine\nprint 'a\n"),
        (".sh", "cat <<EOF\n# text\n  # text\nEOF\n# mine\n"),
        (".sh", 'x="a\n# text\n"\n# mine\n'),
        (".sh", "x='\n# text'\n# mine\n"),
        (".ps1", '$x = @"\n# text\n<# text #>\n"@\n# mine\n'),
    ],
)
def test_a_line_inside_a_string_is_not_a_comment(suffix, code):
    assert [c.text for c in scan(code, suffix)[1]] == ["mine"]


def test_a_comment_after_the_end_of_a_string_is_not_a_line_of_its_own():
    assert scan('x = """\ntext\n""" # trailing\n', ".py")[1] == []


def test_a_long_script_without_functions_is_split_in_linear_time():
    line = "# a line of one long comment block\n"
    code = line * 300_000  # 10 MB; 1.4 MB took 3 s before
    started = time.monotonic()
    pages = split_pages(code, [])
    assert time.monotonic() - started < 20
    assert "".join(text for _, text in pages) == code
    per_page = PAGE_CHARS // len(line)
    assert [first for first, _ in pages] == list(range(1, 300_001, per_page))
