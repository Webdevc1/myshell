"""Turns a command line into tokens.

A word keeps track of which parts were quoted, because quoting changes what happens later:
    echo $HOME '$HOME' "$HOME"  ->  /home/me  $HOME  /home/me
    echo *.py  "*.py"            ->  a.py b.py  *.py
So a Word is a list of (text, mode) parts, mode being "plain", "single" or "double".
$(...) command substitutions are kept whole (with nested parentheses and quotes) and run later.
"""

OPERATORS = ["&&", "||", ">>", "2>&1", "&>", "2>>", "2>", "|", "&", ";", "<", ">", "(", ")", "\n"]


class LexError(Exception):
    def __init__(self, msg, incomplete=False):
        super().__init__(msg)
        self.incomplete = incomplete          # True: the line just isn't finished (open quote etc.)


class Word:
    def __init__(self, parts):
        self.parts = parts                    # [(text, mode)]

    @property
    def text(self):
        return "".join(t for t, _ in self.parts)

    def is_plain(self):
        return all(m == "plain" for _, m in self.parts)

    def __repr__(self):
        return f"Word({self.parts!r})"

    def __eq__(self, other):
        return isinstance(other, Word) and self.parts == other.parts


class Op(str):
    """An operator token like '|' or '&&'."""


def _read_subst(s, i):
    """s[i:] starts with '$(' : return the index just past the matching ')'."""
    depth, j, n = 0, i + 1, len(s)
    while j < n:
        c = s[j]
        if c == "\\":
            j += 2
            continue
        if c == "'":
            k = s.find("'", j + 1)
            if k < 0:
                raise LexError("unterminated quote", incomplete=True)
            j = k + 1
            continue
        if c == '"':
            j += 1
            while j < n and s[j] != '"':
                j += 2 if s[j] == "\\" else 1
            if j >= n:
                raise LexError("unterminated quote", incomplete=True)
            j += 1
            continue
        if c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return j + 1
        j += 1
    raise LexError("unterminated $(", incomplete=True)


def tokenize(s):
    tokens, i, n = [], 0, len(s)
    parts, buf, in_word = [], [], False

    def flush_buf(mode="plain"):
        nonlocal buf
        if buf:
            parts.append(("".join(buf), mode))
            buf = []

    def end_word():
        nonlocal parts, in_word
        flush_buf()
        if in_word:
            tokens.append(Word(parts))
        parts, in_word = [], False

    while i < n:
        c = s[i]
        if c == "#" and not in_word:                         # comment to end of line
            while i < n and s[i] != "\n":
                i += 1
            continue
        if c in " \t":
            end_word()
            i += 1
            continue
        if c == "\\" and i + 1 < n and s[i + 1] == "\n":     # line continuation
            i += 2
            continue
        if c == "\\":
            if i + 1 >= n:
                raise LexError("trailing backslash", incomplete=True)
            flush_buf()
            parts.append((s[i + 1], "single"))
            in_word = True
            i += 2
            continue
        if c == "'":
            k = s.find("'", i + 1)
            if k < 0:
                raise LexError("unterminated single quote", incomplete=True)
            flush_buf()
            parts.append((s[i + 1:k], "single"))
            in_word = True
            i = k + 1
            continue
        if c == '"':
            flush_buf()
            j, out = i + 1, []
            while True:
                if j >= n:
                    raise LexError("unterminated double quote", incomplete=True)
                d = s[j]
                if d == '"':
                    break
                if d == "\\" and j + 1 < n and s[j + 1] in '"\\$`\n':
                    if s[j + 1] != "\n":
                        # keep \$ distinguishable from a real $: store it as a single-quoted piece
                        if out:
                            parts.append(("".join(out), "double"))
                            out = []
                        parts.append((s[j + 1], "single"))
                    j += 2
                    continue
                if d == "$" and s.startswith("$(", j):
                    k = _read_subst(s, j)
                    out.append(s[j:k])
                    j = k
                    continue
                out.append(d)
                j += 1
            parts.append(("".join(out), "double"))
            in_word = True
            i = j + 1
            continue
        if c == "$" and s.startswith("$(", i):
            k = _read_subst(s, i)
            buf.append(s[i:k])
            in_word = True
            i = k
            continue
        if c == "$" and s.startswith("${", i):
            k = s.find("}", i)
            if k < 0:
                raise LexError("unterminated ${", incomplete=True)
            buf.append(s[i:k + 1])
            in_word = True
            i = k + 1
            continue
        op = next((o for o in OPERATORS if s.startswith(o, i)), None)
        if op == "2>&1" or op in ("2>", "2>>"):
            if in_word:                                       # e.g. "file2>x": the 2 belongs to the word
                op = None
        if op is not None:
            end_word()
            tokens.append(Op(op))
            i += len(op)
            continue
        buf.append(c)
        in_word = True
        i += 1
    end_word()
    return tokens
