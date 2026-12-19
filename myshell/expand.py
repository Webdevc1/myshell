"""Word expansion, in the shell's order:
    1. ~ at the start of a word         -> the home directory
    2. $VAR ${VAR} ${VAR:-default} ${#VAR} $? $$ $! $1 $# $@, $(command), $((arithmetic))
    3. field splitting: UNQUOTED results of step 2 are split on whitespace
    4. globbing: unquoted * ? [..] are matched against file names (no match: left as is)
Quotes decide which steps apply: '...' none, "..." only step 2, unquoted all of them.
"""
import ast
import glob as globmod
import operator
import os

GLOB_CHARS = set("*?[")


class ExpansionError(Exception):
    pass


def _arith(expr, lookup):
    ops = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Mod: operator.mod,
           ast.Pow: operator.pow, ast.LShift: operator.lshift, ast.RShift: operator.rshift,
           ast.BitAnd: operator.and_, ast.BitOr: operator.or_, ast.BitXor: operator.xor}
    cmps = {ast.Lt: operator.lt, ast.Gt: operator.gt, ast.LtE: operator.le, ast.GtE: operator.ge,
            ast.Eq: operator.eq, ast.NotEq: operator.ne}

    def ev(n):
        if isinstance(n, ast.Constant) and isinstance(n.value, int):
            return n.value
        if isinstance(n, ast.Name):
            v = lookup(n.id)
            try:
                return int(v) if v else 0
            except ValueError:
                raise ExpansionError(f"{n.id}: not a number")
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd, ast.Not)):
            v = ev(n.operand)
            return -v if isinstance(n.op, ast.USub) else v if isinstance(n.op, ast.UAdd) else int(not v)
        if isinstance(n, ast.BinOp):
            a, b = ev(n.left), ev(n.right)
            if isinstance(n.op, (ast.Div, ast.FloorDiv)):
                if b == 0:
                    raise ExpansionError("division by 0")
                q = abs(a) // abs(b)
                return q if (a >= 0) == (b >= 0) else -q          # truncate toward zero, like bash
            if type(n.op) in ops:
                return ops[type(n.op)](a, b)
        if isinstance(n, ast.Compare) and len(n.ops) == 1 and type(n.ops[0]) in cmps:
            return int(cmps[type(n.ops[0])](ev(n.left), ev(n.comparators[0])))
        if isinstance(n, ast.BoolOp):
            vals = [ev(v) for v in n.values]
            return int(all(vals)) if isinstance(n.op, ast.And) else int(any(vals))
        raise ExpansionError(f"bad arithmetic expression: {expr}")

    src = expr.replace("&&", " and ").replace("||", " or ").replace("/", "//").replace("////", "//")
    src = src.replace("!=", "\0").replace("!", " not ").replace("\0", "!=")
    try:
        return ev(ast.parse(src.strip() or "0", mode="eval").body)
    except SyntaxError:
        raise ExpansionError(f"bad arithmetic expression: {expr}")


class Expander:
    def __init__(self, shell):
        self.sh = shell

    def var(self, name):
        sh = self.sh
        if name == "?":
            return str(sh.last_status)
        if name == "$":
            return str(os.getpid())
        if name == "!":
            return str(sh.last_bg_pid or "")
        if name == "#":
            return str(len(sh.args))
        if name in ("@", "*"):
            return " ".join(sh.args)
        if name == "0":
            return sh.name
        if name.isdigit():
            i = int(name)
            return sh.args[i - 1] if i <= len(sh.args) else ""
        return sh.vars.get(name, "")

    def substitute(self, text):
        """Expand $-things in text. -> list of (string, came_from_expansion)."""
        out, lit, i, n = [], [], 0, len(text)
        while i < n:
            c = text[i]
            if c != "$" or i + 1 >= n:
                lit.append(c)
                i += 1
                continue
            if lit:
                out.append(("".join(lit), False))
                lit = []
            nxt = text[i + 1]
            if text.startswith("$((", i):
                end = self._match_paren(text, i + 1)
                out.append((str(_arith(text[i + 3:end - 2], self.var)), True))
                i = end
            elif nxt == "(":
                end = self._match_paren(text, i + 1)
                out.append((self.sh.capture(text[i + 2:end - 1]).rstrip("\n"), True))
                i = end
            elif nxt == "{":
                end = text.find("}", i)
                out.append((self._braced(text[i + 2:end]), True))
                i = end + 1
            elif nxt in "?$!#@*" or nxt.isdigit():
                out.append((self.var(nxt), True))
                i += 2
            elif nxt.isalpha() or nxt == "_":
                j = i + 1
                while j < n and (text[j].isalnum() or text[j] == "_"):
                    j += 1
                out.append((self.var(text[i + 1:j]), True))
                i = j
            else:
                lit.append(c)
                i += 1
        if lit:
            out.append(("".join(lit), False))
        return out

    @staticmethod
    def _match_paren(text, start):
        depth, j = 0, start
        while j < len(text):
            if text[j] == "(":
                depth += 1
            elif text[j] == ")":
                depth -= 1
                if depth == 0:
                    return j + 1
            j += 1
        raise ExpansionError("unbalanced parentheses")

    def _braced(self, inner):
        if inner.startswith("#"):
            return str(len(self.var(inner[1:])))
        for op in (":-", ":=", ":+", ":?"):
            if op in inner:
                name, word = inner.split(op, 1)
                val = self.var(name)
                word = "".join(t for t, _ in self.substitute(word))
                if op == ":-":
                    return val or word
                if op == ":=":
                    if not val:
                        self.sh.vars[name] = word
                    return val or word
                if op == ":+":
                    return word if val else ""
                if not val:
                    raise ExpansionError(f"{name}: {word or 'parameter null or not set'}")
                return val
        return self.var(inner)

    # ---- whole words ---------------------------------------------------------------------------
    def word(self, w, split=True, do_glob=True):
        """A lexer Word -> list of final strings (several if split or globbed, maybe none)."""
        pieces = []                         # (text, quoted, from_expansion)
        for idx, (text, mode) in enumerate(w.parts):
            if mode == "single":
                pieces.append((text, True, False))
                continue
            if mode == "plain" and idx == 0 and text.startswith("~"):
                head, sep, rest = text.partition("/")
                if head == "~":
                    text = self.sh.vars.get("HOME", os.path.expanduser("~")) + sep + rest
                elif head == "~+":
                    text = os.getcwd() + sep + rest
            for s, expanded in self.substitute(text):
                pieces.append((s, mode == "double", expanded))
        fields, cur, started = [], [], False
        for text, quoted, expanded in pieces:
            if expanded and not quoted and split:
                chunks = text.split()
                if not chunks:
                    continue
                if text[:1].isspace() and started:
                    fields.append(cur)
                    cur, started = [], False
                for k, chunk in enumerate(chunks):
                    if k:
                        fields.append(cur)
                        cur = []
                    cur.append((chunk, False))
                    started = True
                if text[-1:].isspace():
                    fields.append(cur)
                    cur, started = [], False
            else:
                cur.append((text, quoted))
                started = True
        if started or (cur and any(t for t, _ in cur)):
            fields.append(cur)
        elif not fields and any(q for _, q, _ in pieces):
            fields.append([("", True)])                   # "" is an empty argument, not nothing
        out = []
        for f in fields:
            literal = "".join(t for t, _ in f)
            if do_glob and any(not q and GLOB_CHARS & set(t) for t, q in f):
                pattern = "".join(t if not q else globmod.escape(t) for t, q in f)
                matches = sorted(globmod.glob(pattern))
                out.extend(matches if matches else [literal])
            else:
                out.append(literal)
        return out

    def words(self, ws):
        out = []
        for w in ws:
            out.extend(self.word(w))
        return out

    def single(self, w):
        """For assignments and redirect targets: no splitting or globbing, one string."""
        return " ".join(self.word(w, split=False, do_glob=False))
