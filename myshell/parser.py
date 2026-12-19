"""Tokens -> a syntax tree. The grammar (a small subset of the POSIX shell's):

    list      := and_or ( (';' | '&' | newline) and_or )*  [';' | '&']
    and_or    := pipeline ( ('&&' | '||') pipeline )*
    pipeline  := ['!'] command ( '|' command )*
    command   := '(' list ')' redirect*          a subshell
               | assignment* word* redirect*      a simple command
    redirect  := ('<' | '>' | '>>' | '2>' | '2>>' | '&>') word  |  '2>&1'
"""
from dataclasses import dataclass, field

from .lexer import LexError, Op, Word


@dataclass
class Redirect:
    op: str               # '<', '>', '>>', '2>', '2>>', '&>', '2>&1'
    target: Word | None


@dataclass
class Simple:
    assigns: list         # [(name, Word)]
    words: list           # [Word]
    redirects: list = field(default_factory=list)


@dataclass
class Subshell:
    body: "List"
    redirects: list = field(default_factory=list)


@dataclass
class Pipeline:
    commands: list
    negate: bool = False


@dataclass
class AndOr:
    first: Pipeline
    rest: list            # [(op, Pipeline)]


@dataclass
class List:
    items: list           # [(AndOr, background: bool)]


REDIRECTS = {"<", ">", ">>", "2>", "2>>", "&>", "2>&1"}


def is_assignment(w: Word):
    if not w.parts or w.parts[0][1] != "plain":
        return False
    head = w.parts[0][0]
    name, eq, _ = head.partition("=")
    return bool(eq) and name and (name[0].isalpha() or name[0] == "_") and all(c.isalnum() or c == "_" for c in name)


class Parser:
    def __init__(self, tokens):
        self.toks, self.i = tokens, 0

    def peek(self):
        return self.toks[self.i] if self.i < len(self.toks) else None

    def take(self):
        t = self.peek()
        self.i += 1
        return t

    def parse(self):
        lst = self.list_(top=True)
        if self.peek() is not None:
            raise LexError(f"syntax error near unexpected token '{self.peek()}'")
        return lst

    def _skip_newlines(self):
        while self.peek() == "\n" and isinstance(self.peek(), Op):
            self.take()

    def list_(self, top=False):
        items = []
        self._skip_newlines()
        while self.peek() is not None and not (isinstance(self.peek(), Op) and self.peek() == ")"):
            ao = self.and_or()
            bg = False
            t = self.peek()
            if isinstance(t, Op) and t in (";", "&", "\n"):
                self.take()
                bg = t == "&"
            items.append((ao, bg))
            self._skip_newlines()
        return List(items)

    def and_or(self):
        first = self.pipeline()
        rest = []
        while isinstance(self.peek(), Op) and self.peek() in ("&&", "||"):
            op = self.take()
            self._skip_newlines()
            if self.peek() is None:
                raise LexError(f"expected a command after '{op}'", incomplete=True)
            rest.append((str(op), self.pipeline()))
        return AndOr(first, rest)

    def pipeline(self):
        negate = False
        t = self.peek()
        if isinstance(t, Word) and t.text == "!" and t.is_plain():
            self.take()
            negate = True
        cmds = [self.command()]
        while isinstance(self.peek(), Op) and self.peek() == "|":
            self.take()
            self._skip_newlines()
            if self.peek() is None:
                raise LexError("expected a command after '|'", incomplete=True)
            cmds.append(self.command())
        return Pipeline(cmds, negate)

    def command(self):
        t = self.peek()
        if isinstance(t, Op) and t == "(":
            self.take()
            body = self.list_()
            if not (isinstance(self.peek(), Op) and self.peek() == ")"):
                raise LexError("expected ')'", incomplete=self.peek() is None)
            self.take()
            return Subshell(body, self.redirects())
        assigns, words, redirects = [], [], []
        while True:
            t = self.peek()
            if isinstance(t, Op) and t in REDIRECTS:
                redirects.append(self.redirect())
            elif isinstance(t, Word):
                self.take()
                if not words and is_assignment(t):
                    head, rest = t.parts[0][0].split("=", 1), t.parts[1:]
                    assigns.append((head[0], Word(([(head[1], "plain")] if head[1] else []) + rest)))
                else:
                    words.append(t)
            else:
                break
        if not assigns and not words and not redirects:
            raise LexError(f"syntax error near unexpected token '{t if t is not None else 'newline'}'", incomplete=t is None)
        return Simple(assigns, words, redirects)

    def redirects(self):
        out = []
        while isinstance(self.peek(), Op) and self.peek() in REDIRECTS:
            out.append(self.redirect())
        return out

    def redirect(self):
        op = str(self.take())
        if op == "2>&1":
            return Redirect(op, None)
        target = self.take()
        if not isinstance(target, Word):
            raise LexError(f"expected a file name after '{op}'", incomplete=target is None)
        return Redirect(op, target)


def parse(tokens):
    return Parser(tokens).parse()
