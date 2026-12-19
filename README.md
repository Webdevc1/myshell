# MyShell

A Unix shell written in Python on top of the raw operating-system calls: `fork`, `execvp`,
`pipe`, `dup2`, `waitpid`, `setpgid`, `tcsetpgrp` and signals. No `subprocess`, no
`shell=True`. Every pipe and every process is wired up by hand.

```
$ python -m myshell
me@myshell:~$ cat access.log | grep 404 | sort | uniq -c | sort -rn | head -3 > top.txt
me@myshell:~$ echo "found $(wc -l < top.txt) lines, $((6 * 7)) is the answer" && cat top.txt
me@myshell:~$ sleep 100
^Z
[1]+  Stopped    sleep 100
me@myshell:~$ bg
[1]+ sleep 100 &
me@myshell:~$ kill %1
```

## Features

| Area | Supported |
| --- | --- |
| Running programs | Searches `PATH`, passes the environment, reports `command not found` (exit 127) |
| Pipelines | `a \| b \| c`, any length, plus `!` to negate the exit status |
| Redirection | `<`  `>`  `>>`  `2>`  `2>>`  `2>&1`  `&>` |
| Command lists | `;`  `&&`  `\|\|`  `&` (background), `( subshells )`, newlines, `\` line continuation |
| Quoting | `'single'` (literal), `"double"` (expands variables), `\` escapes |
| Expansion | `$VAR`, `${VAR}`, `${VAR:-default}`, `${VAR:=x}`, `${#VAR}`, `$?`, `$$`, `$!`, `$1`, `$#`, `$@`, `~`, `$(command)`, `$((arithmetic))`, globs `* ? [..]`, word splitting |
| Job control | Ctrl+C, Ctrl+Z, `jobs`, `fg`, `bg`, `kill %1`, `wait`, "[1]+ Done" notices |
| Builtins | `cd` (incl. `cd -`), `pwd`, `echo`, `export`, `unset`, `alias`, `unalias`, `source`, `type`, `read`, `history`, `exit`, `true`, `false`, `help` |
| Usability | Coloured prompt showing the last exit code, arrow-key history (readline), multi-line input when a quote or `\|` is left open, `~/.myshellrc`, scripts with arguments, `-c "..."` |

## How it works

```
"ls -l | grep py > out.txt"
    lexer.py   ->  [ls] [-l] | [grep] [py] > [out.txt]           words remember which parts were quoted
    parser.py  ->  Pipeline(Simple(ls -l), Simple(grep py, redirect > out.txt))
    expand.py  ->  variables, $(...), $((...)), word splitting, globs
    shell.py   ->  pipe(), fork() twice, dup2(), execvp(), waitpid()
```

**Pipelines.**
- **Wiring.** For `a | b`, the shell calls `pipe()`, getting a read end and a write end, then
  `fork()`s twice. Child `a` does `dup2(write_end, 1)`, so its stdout is the pipe; child `b`
  does `dup2(read_end, 0)`. Each child then calls `execvp()`, which replaces the copied Python
  process with the real program.
- **The classic bug.** Every process, including the shell, must close the pipe ends it isn't
  using. Otherwise `b` never sees end-of-file, because some process still holds the write end
  open, and the pipeline hangs forever.

**Redirection** is the same `dup2` trick. `> out.txt` opens the file and `dup2()`s it onto fd 1,
so the program just writes to "stdout" without knowing. `2>&1` is `dup2(1, 2)`, which is why
`cmd > f 2>&1` and `cmd 2>&1 > f` behave differently.

**Builtins.** `cd` can't be a separate program: a child that changes its directory doesn't move
the shell. So a lone builtin runs inside the shell process, with its redirections applied to
the shell's own file descriptors and undone afterwards. In a pipeline (`pwd | cat`) it runs in
a forked child like anything else.

**Job control.**
- **Process groups.** Each pipeline gets its own process group (`setpgid`, called in both parent
  and child to avoid a race), so one signal can reach every process in it.
- **Terminal handover.** The terminal is handed to the foreground job with `tcsetpgrp`. Ctrl+C
  (SIGINT) and Ctrl+Z (SIGTSTP) are sent by the terminal driver to the foreground group, so
  they hit the job and not the shell.
- **Waiting.** The shell waits with `waitpid(-pgid, WUNTRACED)`, which also returns when a job
  is *stopped*. It then takes the terminal back and records the job as Stopped.
- **Resuming.** `fg` and `bg` send SIGCONT to the group; `fg` also hands the terminal over again.
- **Ignored signals.** The shell itself ignores SIGTSTP, SIGTTIN and SIGTTOU, and children reset
  them to the default before `exec`.

**Expansion** follows the POSIX order:
1. tilde (`~`);
2. parameters, `$(...)` and `$((...))`;
3. word splitting, applied only to *unquoted* expansion results;
4. globbing, applied only to *unquoted* `* ? [`.

That's why the lexer keeps a quoted/unquoted flag for every part of a word: `"$X"*.txt` splits
nothing but still globs the `*`.
`$(...)` forks a copy of the shell with its stdout going into a pipe and reads everything back.
Arithmetic is parsed with Python's `ast` module and only integer operators are allowed, so
nothing can be executed through it.

## Tests

```
pip install pytest
python -m pytest -q
```

There are 27 tests covering parsing, quoting, splitting, pipes, every redirection, `&&`/`||`,
globs, `$(...)`, arithmetic, builtins, background jobs and scripts.

Three of them drive the shell through a real **pseudo-terminal**:
- Ctrl+C kills `sleep 30` and the shell answers `$?` = 130;
- Ctrl+Z stops a job, then `jobs`, `bg` and `kill %1` handle it;
- `fg` brings a background job back.

## Windows

`fork`, process groups and terminal control don't exist on Windows. There MyShell falls back
to `subprocess` for pipelines and redirection: no job control, no subshells. For the real
thing, use WSL (`wsl python3 -m myshell`) or Linux/macOS.

## Limits

No `if`/`for`/`while`/functions (it's a command shell, not a full scripting language), no
here-documents, no `$PS1` customisation.
