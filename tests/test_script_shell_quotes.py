"""No quote or here-document of a shell script hides the functions after it (#716)."""

from __future__ import annotations

import shutil
import subprocess
import time

import pytest

from openkb.script_text import scan

# Follows every case below. The last line has a quote for a string that was
# opened by mistake.
AFTER = """
# Перезапускає сервіс
restart_service() {
  # Чекає на порт
  systemctl restart "$1"
}
# Copies the base
backup() {
  tar czf 'b.tgz' /srv
}
echo 'x'
"""
FUNCTIONS = ["restart_service", "backup"]
COMMENTS = ["Перезапускає сервіс", "Чекає на порт", "Copies the base"]

FORMS = [
    # a command in backticks inside "..."
    """NAME="`sed 's/"//g' /etc/os-release | head -1`" """,
    """x="`echo "a" 'b"c'` d'e" """,
    """x="`echo \\`cat 'a"b'\\``" """,
    """x=`echo "it's"`; y=`echo 'a"b'`""",
    "x=`date # don't`",
    '''x="a `# it's a note` b"''',
    # a command in "$( ... )"
    """x="$(sed 's/"//g' f)" """,
    """x="$(echo "$(echo ')"')")" """,
    """x="$(echo `echo '"'`)" """,
    # quotes in the replacement of a variable
    """x="${y//'"'/}" """,
    """x="${y//\\"/}" """,
    """x="${y//"'"/}" """,
    """x="${y%%'"'*}${z#"'"}" """,
    """x="${a[0]//'"'/}${!b//'"'/}" """,
    """x=${y//\\'/}; z=${y//'"'/}; w=${y//"'"/}""",
    # in the other forms an apostrophe inside "..." is a plain character for sh
    """x="${y:-it's}" """,
    """x="${y:+don't "$z" }" """,
    """x="${y:-$(echo "it's")}" """,
    """x="${y:-}}'" """,
    """x="${y:-'"'}" """,
    # here-documents with any end word
    "cat <<!\nit's\n!",
    "cat <<EOF-1\nit's\nEOF-1",
    "cat <<КІНЕЦЬ\nit's\nКІНЕЦЬ",
    "cat <<'EOF'\nit's\nEOF",
    "cat <<E'O'F\nit's\nEOF",
    'cat <<"END OF TEXT"\nit\'s\nEND OF TEXT',
    "cat <<\\EOF\nit's\nEOF",
    "cat <<-ДЕ.1\n\tit's\n\tДЕ.1",
    "cat << EOF >f; echo '\"'\nit's\nEOF",
    'x="$(cat <<%%\nit\'s\n%%\n)"',
    "x=`cat <<!\nit's\n!\n`",
    # other places where a quote or "<<" means nothing
    "echo \\' \\\" $'it\\'s' $\"it's\"",
    "x=$((1 << 2)); y=$((x<<y)); (( x <<= 1 ))",
    "cat <<<it\\'s",
    "[[ $x == *\\'* ]] && echo ${#x} a#\\'b",
    "case $x in\n  \\') echo '\"' ;;\n  *) echo \"it's\" ;;\nesac",
]


@pytest.mark.parametrize("form", FORMS)
def test_everything_after_the_form_is_found(form):
    script = f"#!/bin/bash\n{form}{AFTER}"
    shells = [path for name in ("bash", "dash") if (path := shutil.which(name))]
    checks = [subprocess.run([path, "-n"], input=script.encode()) for path in shells]
    assert not checks or any(done.returncode == 0 for done in checks), "not a valid script"
    definitions, comments = scan(script, ".sh")
    assert [d.name for d in definitions] == FUNCTIONS
    assert [c.text for c in comments] == COMMENTS


@pytest.mark.parametrize(
    "form",
    [
        "x='",  # not valid, so everything after it is read
        'x="$(echo',
        "x=`echo 'a",
        "x=$'a",
        # valid, but the end of the here-document is not on a line of its own
        "x=$(cat <<EOF\nit's\nEOF)",
    ],
)
def test_nothing_is_hidden_when_the_reader_is_not_sure(form):
    script = f"{form}{AFTER}"
    definitions, comments = scan(script, ".sh")
    assert [d.name for d in definitions] == FUNCTIONS
    assert [c.text for c in comments] == COMMENTS


@pytest.mark.parametrize(
    ("suffix", "piece"),
    [
        (".sh", "x=`a 'b"),
        (".sh", '"`'),
        (".sh", '"${x//'),
        (".sh", '"${x:-"$(`'),
        (".sh", "'\nf() {\n}\n'"),
        (".sh", "'\nf() {\n"),
        (".sh", "cat <<!\n!\n"),
        (".ps1", "@“\n"),
        (".ps1", "“$("),
    ],
)
def test_many_quotes_are_read_in_linear_time(suffix, piece):
    code = piece * (300_000 // len(piece))
    started = time.monotonic()
    scan(code, suffix)
    assert time.monotonic() - started < 20


@pytest.mark.parametrize(
    "text",
    [
        "$x = “it’s”",
        "$x = “it's”",
        '$x = "it\'s”; $y = ‘a"b’',
        "$x = @“\nit's\n”@",
        "$x = “a “”b's”” c”",
    ],
)
def test_typographic_quotes_of_powershell(text):
    script = f"{text}\n# note\nfunction A {{\n}}\nfunction B {{\n}}\n$z = 'x'\n"
    definitions, comments = scan(script, ".ps1")
    assert [d.name for d in definitions] == ["A", "B"]
    assert [c.text for c in comments] == ["note"]


def test_a_help_block_above_an_attribute_belongs_to_the_function():
    script = "<# help #>\n[Obsolete()]\n[Alias('x')]\nfunction A {\n}\n"
    definitions, comments = scan(script, ".ps1")
    assert (definitions[0].start, comments[0].owner) == (1, "A")


def test_a_whole_function_in_a_string_means_that_the_reader_is_not_sure():
    """``name() {`` with its ``}``: dev finds it, so do we. Code of awk is no sign."""
    text = "\n# text\nsetup() {\n  :\n}\n"
    assert [d.name for d in scan(f"bash -c '{text}'{AFTER}", ".sh")[0]] == ["setup", *FUNCTIONS]
    awk = "\n# text\nfunction half(x) {\n  return x / 2\n}\n"
    definitions, comments = scan(f"awk '{awk}'{AFTER}", ".sh")
    assert [d.name for d in definitions] == FUNCTIONS
    assert [c.text for c in comments] == COMMENTS
