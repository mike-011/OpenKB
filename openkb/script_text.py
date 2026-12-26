"""Scripts as Markdown: what the comments say, then the code.

Scripts are only read, never imported or run.
"""

from __future__ import annotations

import ast
import codecs
import io
import re
import tokenize
from bisect import bisect_left
from heapq import heappop, heappush
from pathlib import Path
from typing import NamedTuple

# Extension -> language of the Markdown code block.
SCRIPT_LANGUAGES = {
    ".sh": "bash",
    ".bat": "bat",
    ".cmd": "bat",
    ".ps1": "powershell",
    ".py": "python",
}

# Encodings Russian and Ukrainian scripts are found in when they are not UTF-8.
# koi8_u and cp1125 are the Ukrainian variants of koi8_r and cp866 and differ
# from them in a few letters only.
_CYRILLIC = ("cp1251", "cp866", "koi8_u", "cp1125", "koi8_r")
# Letters of Russian and Ukrainian text, the most frequent first.
_LETTERS = "оаеинтрсвлкмдпуяьзбгчйіхжшюцїєщфґыэъё"
_WEIGHT = {letter: len(_LETTERS) - i for i, letter in enumerate(_LETTERS)}
_RUN = re.compile(r"(.)\1{2,}")
_WORD = re.compile(r"\w+")
_BATCH_COMMENT = re.compile(r"\s*@?(?:rem(?=\s|$)|::)(.*)", re.IGNORECASE)
_SHELL_COMMENT = re.compile(r"\s*#+(?!!)(.*)")
_BATCH_LABEL = re.compile(r"^:(?!:)[ \t]*(\w[\w.-]*)", re.MULTILINE)
# A line that starts a function or class, for the languages without a tokenizer.
_DEFINITION = {
    ".sh": re.compile(
        r"^[ \t]*(?:function[ \t]+([\w:.-]+)|([\w:.-]+)[ \t]*\([ \t]*\))", re.MULTILINE
    ),
    ".bat": _BATCH_LABEL,
    ".cmd": _BATCH_LABEL,
    ".ps1": re.compile(
        r"^[ \t]*(?:function|filter|class)[ \t]+([\w:-]+)", re.MULTILINE | re.IGNORECASE
    ),
    ".py": re.compile(r"^[ \t]*(?:async[ \t]+)?(?:def|class)[ \t]+(\w+)", re.MULTILINE),
}

# The comments and strings, where no definition can be. They are read from left
# to right in one pass, so a quote in a comment opens nothing and the reverse.
# An open block comment, here-string or ''' reaches to the end of the file; an
# unclosed quote hides nothing.
_TOKENS = {
    ".sh": re.compile(
        r"""(?P<hide>(?<![^\s;&|()])\#[^\n]*|'[^']*')
        |(?P<ansi>\$'[^'\\]*(?:\\.[^'\\]*)*(?:(?P<closed>')|\Z))
        |(?<!<)<<(?!<)(?P<dash>-?)[ \t]*\\?(?P<quote>["']?)(?P<word>[A-Za-z_]\w*)(?P=quote)
        |(?<![^\s;&|()])(?P<case>case(?=[ \t][^\n;]{0,200}?(?:[ \t]|\n[ \t]{0,100})in(?!\S)))
        |(?<![^\s;&|()])(?P<esac>esac(?![\w-]))
        |(?P<dquote>")|(?P<open>\()|(?P<close>\))|(?P<newline>\n)|\\.""",
        re.VERBOSE | re.DOTALL,
    ),
    ".ps1": re.compile(
        r"""(?P<block><\#(?:.*?\#>|.*))
        |(?P<hide>(?<![\w$])\#[^\n]*|@(["'])[ \t]*\n(?:.*?^\3@|.*)|'[^']*')
        |(?P<dquote>")|(?P<open>\()|(?P<close>\))|`.""",
        re.VERBOSE | re.DOTALL | re.MULTILINE,
    ),
    ".py": re.compile(
        r"""(?P<hide>\#[^\n]*
        |\"\"\"[^"\\]*(?:(?:\\.|"(?!""))[^"\\]*)*(?:\"\"\"|\\?\Z)
        |'''[^'\\]*(?:(?:\\.|'(?!''))[^'\\]*)*(?:'''|\\?\Z)
        |'[^'\\\n]*(?:\\.[^'\\\n]*)*'|"[^"\\\n]*(?:\\.[^"\\\n]*)*")|\\.""",
        re.VERBOSE | re.DOTALL,
    ),
}
# The next thing that matters inside "...": its end, or code in "$( ... )".
_IN_QUOTES = {
    ".sh": re.compile(r'(?P<end>")|(?P<code>\$\()|\\.', re.DOTALL),
    ".ps1": re.compile(r'""|(?P<end>")|(?P<code>\$\()|`.', re.DOTALL),
}


def _starts_command(code: str, position: int) -> bool:
    """Tell whether the shell word at *position* is a command and not an argument."""
    before = position - 1
    while before >= 0 and code[before] in " \t":
        before -= 1
    if before < 0 or code[before] in "\n;&|()":
        return True
    return code[max(0, before - 3) : before + 1].endswith(("then", "do", "else"))


def _hidden(
    code: str, suffix: str
) -> tuple[list[tuple[int, int]], list[re.Match[str]], list[tuple[int, int]]]:
    """Return the spans of the comments and strings in *code*, its block comments,
    and the spans of the strings alone.
    """
    tokens = _TOKENS.get(suffix)
    spans: list[tuple[int, int]] = []
    blocks: list[re.Match[str]] = []
    strings: list[tuple[int, int]] = []
    if tokens is None:  # batch files have neither block comments nor long strings
        return spans, blocks, strings
    lines: dict[str, list[int]] = {}  # where each line is, to find the end of a here-document
    offset = 0
    for line in code.split("\n") if suffix == ".sh" else ():
        for key in {line, "\t" + line.lstrip("\t")}:  # "<<-" allows leading tabs
            lines.setdefault(key, []).append(offset)
        offset += len(line) + 1
    pending: list[str] = []  # here-documents that start on the next line
    # For each open "$(": how many "(" and which "case" are open around it.
    stack: list[tuple[int, list[int]]] = []
    cases: list[int] = []  # for each open "case", the number of "(" at its start
    depth = position = start = 0  # start: of the text inside "..."
    quoted = False
    while match := (_IN_QUOTES[suffix] if quoted else tokens).search(code, position):
        kind, position = match.lastgroup, match.end()
        if quoted:
            if kind in ("end", "code"):
                spans.append((start, match.start()))
                strings.append(spans[-1])
                quoted = False
            if kind == "code":
                stack.append((depth, cases))
                depth, cases = 0, []
        elif kind == "dquote":
            quoted, start = True, position
        elif kind == "open":
            depth += 1
        elif kind == "close" and cases and cases[-1] == depth:
            continue  # the ")" after a pattern of "case" closes nothing
        elif kind == "close" and depth:
            depth -= 1
        elif kind == "close" and stack:
            (depth, cases), quoted, start = stack.pop(), True, position
        elif kind == "case" and _starts_command(code, match.start()):
            cases.append(depth)
        elif kind == "esac" and cases and _starts_command(code, match.start()):
            cases.pop()
        elif kind == "block":
            spans.append(match.span())
            blocks.append(match)
        elif kind == "hide" or (kind == "ansi" and match["closed"]):
            spans.append(match.span())
            if not match[0].startswith("#"):
                strings.append(match.span())
        elif kind == "word":
            pending.append(("\t" if match["dash"] else "") + match["word"])
        elif kind == "newline" and pending:
            for word in pending:
                found = lines.get(word, [])
                index = bisect_left(found, position)
                if index == len(found):
                    continue  # no end: more likely "<<" meant something else
                end = code.find("\n", found[index])
                end = len(code) if end < 0 else end
                spans.append((position, end))
                strings.append(spans[-1])
                position = end + 1
            pending = []
    return spans, blocks, strings


def _blank(code: str, spans: list[tuple[int, int]], fill: str = " ") -> str:
    """Return *code* with the *spans* filled with *fill*; the lines stay."""
    parts, done = [], 0
    for start, end in spans:
        parts += [code[done:start], re.sub(r"[^\n]", fill, code[start:end])]
        done = end
    return "".join([*parts, code[done:]])


_REST_IS_BLANK = re.compile(r"[^\S\n]*(?=\n|\Z)")


def _help_blocks(code: str, blocks: list[re.Match[str]]) -> list[tuple[int, int, str]]:
    """Return ``(first line, last line, text)`` of the block comments that start a line.

    The last line is 0 if code follows the block on it.
    """
    found = []
    line, counted = 1, 0
    for block in blocks:
        line += code.count("\n", counted, block.start())
        counted = block.start()
        # No slices of the line here: one line can hold very many blocks.
        before = counted - 1
        while before >= 0 and code[before] in " \t":
            before -= 1
        if (before >= 0 and code[before] != "\n") or not block[0].endswith("#>"):
            continue
        ends_line = _REST_IS_BLANK.match(code, block.end())
        last = line + block[0].count("\n") if ends_line else 0
        found.append((line, last, " ".join(block[0][2:-2].split())))
    return found


def _score(text: str) -> float:
    """How much *text* looks like Russian or Ukrainian; higher is better."""
    score = 0.0
    # Runs such as a ruler drawn with one character say nothing about language.
    for word in _WORD.findall(_RUN.sub(" ", text)):
        foreign = [c for c in word if ord(c) > 127]
        if not foreign:
            continue
        score += sum(_WEIGHT.get(c.lower(), -20) for c in foreign)
        # "пРИВЕТ" is the usual sign of KOI8 read as cp1251 or the reverse.
        if len(word) > 1 and word != word.lower() and word not in (word.upper(), word.capitalize()):
            score -= 20 * len(foreign)
        # A Cyrillic letter inside a Latin word: Western text. The Latin "i" is
        # common in Ukrainian text typed without a Ukrainian layout.
        if re.search(r"[a-hj-z]", word, re.IGNORECASE):
            score -= 40 * len(foreign)
    return score - 20 * text.count("\ufffd")


def decode_script(data: bytes) -> str:
    """Decode *data*, telling the Cyrillic encodings apart by letter frequency."""
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", errors="replace")
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        pass
    candidates = [data.decode(name, errors="replace") for name in _CYRILLIC]
    best = max(candidates, key=_score)
    return best if _score(best) > 0 else data.decode("cp1252", errors="replace")


def _looks_greek(data: bytes) -> bool:
    """Greek marks one vowel in most words; Cyrillic read as Greek does not."""
    text = data.decode("cp1253", errors="replace")
    words = re.findall(r"[\u0370-\u03ff]{3,}", text)
    marked = sum(1 for word in words if re.search("[άέήίόύώ]", word))
    return marked * 2 > len(words)


def decode_if_cyrillic(data: bytes) -> str | None:
    """Decode *data* if it is clearly Russian or Ukrainian in an old encoding.

    ``None`` means "leave it to the usual path": UTF-8, too little Cyrillic to
    be sure, or another language. The limits were measured on texts in 24
    languages; Greek was the only one that needed a check of its own.
    """
    try:
        data.decode("utf-8")
        return None
    except UnicodeDecodeError:
        pass
    text = max((data.decode(name, errors="replace") for name in _CYRILLIC), key=_score)
    foreign = sum(ord(c) > 127 for c in text)
    letters = {c for c in text.lower() if c in _WEIGHT}
    if len(letters) < 10 or _score(text) < 20 * foreign or _looks_greek(data):
        return None
    return text.replace("\r\n", "\n").replace("\r", "\n")


class Definition(NamedTuple):
    """A function, class or label. ``start`` includes the comments right above it."""

    start: int
    line: int
    end: int
    name: str


class Comment(NamedTuple):
    """A block of whole-line comments, or a docstring."""

    line: int
    text: str
    owner: str  # the function or class it belongs to, or ""


def _line_comments(
    code: str, suffix: str, blocks: list[re.Match[str]], strings: list[tuple[int, int]]
) -> list[tuple[int, str]]:
    """Return ``(line number, text)`` for every block of whole-line comments."""
    pattern = _BATCH_COMMENT if suffix in (".bat", ".cmd") else _SHELL_COMMENT
    comments = [(first, text) for first, _, text in _help_blocks(code, blocks) if text]
    # Not spaces for a string: a comment after its last line is not a whole line.
    code = _blank(code, strings, "_")
    code = _blank(code, [block.span() for block in blocks if block[0].endswith("#>")])
    line_blocks: list[tuple[int, list[str]]] = []
    open_block = False
    for number, line in enumerate(code.split("\n"), start=1):
        match = pattern.fullmatch(line)
        text = match[1].strip() if match else ""
        if not any(c.isalnum() for c in text):
            open_block = False  # code, an empty comment or a ruler
        elif open_block:
            line_blocks[-1][1].append(text)
        else:
            line_blocks.append((number, [text]))
            open_block = True
    return sorted(comments + [(number, " ".join(texts)) for number, texts in line_blocks])


def _scan_python(code: str) -> tuple[list[tuple[int, int, str]], list[tuple[int, str]]]:
    """Find definitions and docstrings with the tokenizer; the code is not run.

    The tokenizer, unlike a search by line, is not misled by code inside a string.
    """
    definitions: list[tuple[int, int, str]] = []
    docstrings: list[tuple[int, str]] = []
    skip = {tokenize.COMMENT, tokenize.NL, tokenize.INDENT, tokenize.DEDENT, tokenize.NEWLINE}
    parents: list[tuple[int, str]] = []
    indented = (0, 0)  # the line of the last definition and its indentation
    keyword = ""
    line_start = True
    for token in tokenize.generate_tokens(io.StringIO(code).readline):
        # Python 3.11 goes on after an error and scans the rest of the line again
        # for every character: minutes for one long line. 3.12 stops here too.
        if token.type == tokenize.ERRORTOKEN:
            raise SyntaxError("not Python")
        if token.type == tokenize.DEDENT:
            while parents and parents[-1][0] >= token.start[1]:
                parents.pop()
        if token.type in skip:
            line_start = line_start or token.type == tokenize.NEWLINE
            continue
        if keyword:
            row = token.start[0]
            if row != indented[0]:  # once a line: a long line can hold very many
                indented = (row, len(token.line) - len(token.line.lstrip()))
            column = indented[1]
            while parents and parents[-1][0] >= column:
                parents.pop()
            parents.append((column, token.string))
            definitions.append((row, column, ".".join(name for _, name in parents)))
            keyword = ""
        elif token.string in ("def", "class") and token.type == tokenize.NAME:
            keyword = token.string
        elif line_start and token.type == tokenize.STRING:
            value = ast.literal_eval(token.string)
            if isinstance(value, str) and value.strip():
                docstrings.append((token.start[0], " ".join(value.split())))
        line_start = False
    return definitions, docstrings


def scan(code: str, suffix: str) -> tuple[list[Definition], list[Comment]]:
    """Return the definitions and the comments in *code*, both in file order."""
    spans, blocks, strings = _hidden(code, suffix)
    comments = _line_comments(code, suffix, blocks, strings)
    # Definitions are looked for, and their ends judged, outside comments and strings.
    bare = _blank(code, spans)
    found: list[tuple[int, int, str]] | None = None
    if suffix == ".py":
        try:
            found, docstrings = _scan_python(code)
            comments = sorted(comments + docstrings)
        except (tokenize.TokenError, SyntaxError, ValueError):
            pass  # not valid Python 3: comments and definitions are found by line
    if found is None:
        found = []
        number, counted = 1, 0
        for match in _DEFINITION[suffix].finditer(bare):
            number += bare.count("\n", counted, match.end())
            counted = match.end()
            indent = len(match[0]) - len(match[0].lstrip())
            found.append((number, indent, next(name for name in match.groups() if name)))

    lines = code.split("\n")
    bare_lines = bare.split("\n")
    help_above = {last: first for first, last, _ in _help_blocks(code, blocks) if last}
    if suffix in (".bat", ".cmd"):  # a label reaches to the next one
        ends = [line - 1 for line, _, _ in found[1:]] + [len(lines)] * bool(found)
    else:
        ends = _last_lines(bare_lines, found, suffix)
    definitions: list[Definition] = []
    for (line, _, name), end in zip(found, ends, strict=True):
        previous = definitions[-1] if definitions else None
        start = line
        while start > 1:
            # Where the walk up from the definition before has already been.
            if previous and start == previous.line:
                start = previous.start
                break
            if start - 1 in help_above:
                start = help_above[start - 1]
            elif re.match(r"\s*(#|@|rem\b|::)", lines[start - 2], re.IGNORECASE):
                start -= 1
            else:
                break
        definitions.append(Definition(start, line, end, name))

    owned = []
    enclosing: list[Definition] = []  # started above the comment, the innermost last
    started = 0
    for line, text in comments:
        while started < len(definitions) and definitions[started].start <= line:
            enclosing.append(definitions[started])
            started += 1
        while enclosing and enclosing[-1].end < line:  # comments only go down
            enclosing.pop()
        owned.append(Comment(line, text, enclosing[-1].name if enclosing else ""))
    return definitions, owned


def _last_lines(lines: list[str], found: list[tuple[int, int, str]], suffix: str) -> list[int]:
    """Return where each function of *found* ends, judged by indentation, in one pass."""
    ends = [len(lines)] * len(found)
    unfinished: list[tuple[int, int]] = []  # (-indentation, index): the deepest first
    index = 0
    for number, line in enumerate(lines, start=1):
        text = line.lstrip()
        if suffix == ".py":
            closes = bool(text) and not text.startswith((")", "]", "#"))
        else:
            closes = text.startswith("}")
        if closes:
            while unfinished and -unfinished[0][0] >= len(line) - len(text):
                ends[heappop(unfinished)[1]] = number - 1 if suffix == ".py" else number
        while index < len(found) and found[index][0] == number:
            if suffix != ".py" and line.rstrip().endswith("}"):
                ends[index] = number
            else:
                heappush(unfinished, (-found[index][1], index))
            index += 1
    return ends


def fenced(code: str, suffix: str) -> str:
    """Return *code* as a Markdown code block that no line in it can end."""
    longest = max((len(run) for run in re.findall(r"`+", code)), default=0)
    fence = "`" * max(3, longest + 1)
    return f"{fence}{SCRIPT_LANGUAGES[suffix]}\n{code.rstrip()}\n{fence}"


def comment_line(comment: Comment) -> str:
    owner = f", `{comment.owner}`" if comment.owner else ""
    return f"- Line {comment.line}{owner}: {comment.text}"


def read_script(path: Path) -> str:
    """Return the code of the script at *path* with ``\\n`` line ends."""
    return decode_script(path.read_bytes()).replace("\r\n", "\n").replace("\r", "\n")


def script_to_markdown(path: Path) -> str:
    """Render the script at *path* as a Markdown page."""
    suffix = path.suffix.lower()
    code = read_script(path)
    parts = [f"# {path.name}"]
    _, comments = scan(code, suffix)
    if comments:
        parts.append("## Comments in the script")
        parts.append("\n".join(comment_line(comment) for comment in comments))
    parts += ["## Code", fenced(code, suffix)]
    return "\n\n".join(parts) + "\n"
