import os


def test_echo_quotes_and_variables(sh):
    out, _, code = sh("""X=5; echo hello   world "a  b" 'no $X here' "$X" ${X}px ${MISSING:-default}""")
    assert out == "hello world a  b no $X here 5 5px default\n" and code == 0


def test_field_splitting_and_empty_strings(sh):
    out, _, _ = sh("""V="one   two"; printf '[%s]' $V; echo; printf '[%s]' "$V"; echo; printf '[%s]' ""; echo""")
    assert out == "[one][two]\n[one   two]\n[]\n"


def test_pipes_and_redirections(sh):
    out, err, _ = sh("""printf 'b\\na\\nc\\n' | sort | head -n 2
echo hi > f.txt; echo more >> f.txt; wc -l < f.txt
ls missing_file 2> err.txt; wc -l < err.txt
ls missing_file > both.txt 2>&1; grep -c missing both.txt
cat < nope.txt""")
    assert out.split() == ["a", "b", "2", "1", "1"]
    assert "nope.txt" in err


def test_and_or_status_and_negation(sh):
    out, err, code = sh("false && echo no || echo yes; true; echo $?; false; echo $?; ! false; echo $?; nosuch; echo $?")
    assert out.split() == ["yes", "0", "1", "0", "127"] and "nosuch: command not found" in err


def test_exit_code_of_the_script(sh):
    assert sh("exit 7")[2] == 7
    assert sh("false")[2] == 1


def test_globbing(sh):
    for name in ("a1.py", "a2.py", "b.txt"):
        (sh.path / name).write_text("")
    out, _, _ = sh('echo a*.py "a*.py" b.[tx]xt nomatch*')
    assert out == "a1.py a2.py a*.py b.txt nomatch*\n"


def test_command_substitution_and_arithmetic(sh):
    out, _, _ = sh('echo "files: $(ls | wc -l | tr -d " ")"; N=$(echo 40); echo $((N + 2)) $((7 / 2)) $((-7 / 2)) $((2 ** 10)) $((3 > 2))')
    assert out == "files: 0\n42 3 -3 1024 1\n"


def test_builtins_change_the_shell_itself(sh):
    (sh.path / "sub").mkdir()
    out, _, _ = sh("cd sub; pwd; cd -; (cd /; pwd); pwd | xargs basename; export GREETING=namaste; printenv GREETING; LOCAL=1; printenv LOCAL; echo status $?")
    lines = out.splitlines()
    assert lines[0].endswith("/sub") and lines[2] == "/" and lines[4] == "namaste" and lines[5] == "status 1"
    assert os.path.basename(lines[1]) == sh.path.name


def test_temporary_environment_for_one_command(sh):
    out, _, _ = sh("A=1 printenv A; echo [$A]")
    assert out == "1\n[]\n"


def test_background_jobs_and_wait(sh):
    out, _, _ = sh("sleep 0.3 & echo started; jobs; wait; echo done $?; jobs")
    assert out.splitlines()[0] == "started" and "Running" in out.splitlines()[1] and "sleep 0.3" in out
    assert out.splitlines()[2] == "done 0" and len(out.splitlines()) == 3


def test_alias_type_source_and_read(sh):
    (sh.path / "lib.sh").write_text("GREETING=hello\n")
    out, _, _ = sh("alias ll='ls -a'; type ll; source lib.sh; echo $GREETING; read A B; echo $B-$A", stdin="first second third\n")
    assert out.splitlines() == ["ll is aliased to 'ls -a'", "hello", "second third-first"]


def test_scripts_with_comments_and_continuations(sh, tmp_path):
    script = tmp_path / "s.sh"
    script.write_text("# a comment\necho one \\\n  two  # trailing comment\necho $1 $#\n")
    import subprocess
    import sys
    env = {**os.environ, "PYTHONPATH": str(__import__("conftest").ROOT)}
    p = subprocess.run([sys.executable, "-m", "myshell", str(script), "arg1", "arg2"], capture_output=True, text=True, env=env)
    assert p.stdout == "one two\narg1 2\n"
