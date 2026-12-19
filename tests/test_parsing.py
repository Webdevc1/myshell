from myshell.lexer import LexError, Op, Word, tokenize
from myshell.parser import Simple, Subshell, parse

import pytest


def test_quotes_are_remembered_per_part():
    toks = tokenize("""echo a"b c"'$d'\\e $(echo ")") >> out.txt 2>&1 &""")
    assert toks[1] == Word([("a", "plain"), ("b c", "double"), ("$d", "single"), ("e", "single")])
    assert toks[2] == Word([('$(echo ")")', "plain")])
    assert toks[3:] == [Op(">>"), Word([("out.txt", "plain")]), Op("2>&1"), Op("&")]


def test_grammar():
    tree = parse(tokenize("A=1 B=2 cmd x | grep y && (cd /; ls) || echo no; sleep 1 &"))
    (first, bg1), (second, bg2) = tree.items
    assert not bg1 and bg2
    simple = first.first.commands[0]
    assert isinstance(simple, Simple) and [n for n, _ in simple.assigns] == ["A", "B"] and simple.words[0].text == "cmd"
    assert [op for op, _ in first.rest] == ["&&", "||"]
    assert isinstance(first.rest[0][1].commands[0], Subshell)


@pytest.mark.parametrize("line", ['echo "open', "echo 'open", "ls |", "true &&", "(cd /", "echo \\"])
def test_unfinished_lines_ask_for_more(line):
    with pytest.raises(LexError) as e:
        parse(tokenize(line))
    assert e.value.incomplete


@pytest.mark.parametrize("line", ["| ls", "ls ; ; ls", "echo >", "ls )"])
def test_syntax_errors(line):
    with pytest.raises(LexError):
        parse(tokenize(line))
