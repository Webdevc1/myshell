"""Commands the shell runs itself. They must: `cd` in a child process wouldn't move the shell,
and `export` in a child wouldn't change the shell's environment."""
import os
import signal

from .shell import POSIX, ShellExit, err, out

BUILTINS = {}


def builtin(*names):
    def reg(fn):
        for n in names:
            BUILTINS[n] = fn
        return fn
    return reg


@builtin("cd")
def cd(sh, argv):
    target = argv[1] if len(argv) > 1 else sh.vars.get("HOME", os.path.expanduser("~"))
    if target == "-":
        target = sh.vars.get("OLDPWD", os.getcwd())
        out(target + "\n")
    old = os.getcwd()
    try:
        os.chdir(target)
    except OSError as e:
        err(f"cd: {target}: {e.strerror}")
        return 1
    sh.vars["OLDPWD"], sh.vars["PWD"] = old, os.getcwd()
    return 0


@builtin("pwd")
def pwd(sh, argv):
    out(os.getcwd() + "\n")
    return 0


@builtin("exit")
def exit_(sh, argv):
    raise ShellExit(int(argv[1]) if len(argv) > 1 else sh.last_status)


@builtin("echo")
def echo(sh, argv):
    args, newline = argv[1:], True
    if args and args[0] == "-n":
        args, newline = args[1:], False
    out(" ".join(args) + ("\n" if newline else ""))
    return 0


@builtin("true", ":")
def true(sh, argv):
    return 0


@builtin("false")
def false(sh, argv):
    return 1


@builtin("export")
def export(sh, argv):
    if len(argv) == 1:
        for k in sorted(sh.exported):
            if k in sh.vars:
                out(f"export {k}={sh.vars[k]!r}\n")
        return 0
    for a in argv[1:]:
        name, eq, val = a.partition("=")
        if eq:
            sh.vars[name] = val
        sh.exported.add(name)
        if name in sh.vars:
            os.environ[name] = sh.vars[name]
    return 0


@builtin("unset")
def unset(sh, argv):
    for name in argv[1:]:
        sh.vars.pop(name, None)
        sh.exported.discard(name)
        os.environ.pop(name, None)
    return 0


@builtin("alias")
def alias(sh, argv):
    if len(argv) == 1:
        for k, v in sorted(sh.aliases.items()):
            out(f"alias {k}='{v}'\n")
        return 0
    for a in argv[1:]:
        name, eq, val = a.partition("=")
        if eq:
            sh.aliases[name] = val
        elif name in sh.aliases:
            out(f"alias {name}='{sh.aliases[name]}'\n")
        else:
            err(f"alias: {name}: not found")
            return 1
    return 0


@builtin("unalias")
def unalias(sh, argv):
    for name in argv[1:]:
        sh.aliases.pop(name, None)
    return 0


@builtin("history")
def history(sh, argv):
    for i, line in enumerate(sh.history, 1):
        out(f"{i:5}  {line}\n")
    return 0


@builtin("source", ".")
def source(sh, argv):
    if len(argv) < 2:
        err("source: filename argument required")
        return 2
    try:
        text = open(argv[1]).read()
    except OSError as e:
        err(f"source: {argv[1]}: {e.strerror}")
        return 1
    return sh.run_string(text)


@builtin("type")
def type_(sh, argv):
    import shutil
    status = 0
    for name in argv[1:]:
        if name in sh.aliases:
            out(f"{name} is aliased to '{sh.aliases[name]}'\n")
        elif name in BUILTINS:
            out(f"{name} is a shell builtin\n")
        elif shutil.which(name):
            out(f"{name} is {shutil.which(name)}\n")
        else:
            err(f"type: {name}: not found")
            status = 1
    return status


@builtin("read")
def read(sh, argv):
    line, buf = b"", b""
    while True:                      # byte by byte, so nothing after the newline is consumed
        c = os.read(0, 1)
        if not c or c == b"\n":
            break
        buf += c
    line = buf.decode(errors="replace")
    names = argv[1:] or ["REPLY"]
    parts = line.split(None, len(names) - 1)
    for i, name in enumerate(names):
        sh.vars[name] = parts[i] if i < len(parts) else ""
    return 0 if buf or c else 1


# ---- job control ------------------------------------------------------------------------------
@builtin("jobs")
def jobs(sh, argv):
    if POSIX:
        sh.jobs.reap()
    for jid in sorted(sh.jobs.jobs):
        job = sh.jobs.jobs[jid]
        if job.status == "Done":
            continue
        mark = "+" if jid == max(sh.jobs.jobs) else "-"
        out(f"[{jid}]{mark}  {job.status:<8} {job.text}{' &' if job.status == 'Running' else ''}\n")
    for msg in sh.jobs.done_messages():
        out(msg + "\n")
    return 0


@builtin("fg")
def fg(sh, argv):
    job = sh.jobs.find(argv[1] if len(argv) > 1 else None)
    if job is None:
        err("fg: no such job")
        return 1
    out(job.text + "\n")
    if sh.interactive:
        os.tcsetpgrp(sh.tty, job.pgid)
    job.resume()
    return sh.wait_foreground(job)


@builtin("bg")
def bg(sh, argv):
    job = sh.jobs.find(argv[1] if len(argv) > 1 else None)
    if job is None:
        err("bg: no such job")
        return 1
    job.resume()
    out(f"[{job.id}]+ {job.text} &\n")
    return 0


@builtin("wait")
def wait(sh, argv):
    status = 0
    targets = [sh.jobs.find(a) for a in argv[1:]] if len(argv) > 1 else list(sh.jobs.jobs.values())
    for job in targets:
        if job is None:
            continue
        while job.status == "Running":
            try:
                pid, st = os.waitpid(-job.pgid, 0)
            except ChildProcessError:
                break
            job.update(pid, st)
        status = job.exit_code
        sh.jobs.jobs.pop(job.id, None)
    return status


@builtin("kill")
def kill(sh, argv):
    sig, targets = signal.SIGTERM, argv[1:]
    if targets and targets[0].startswith("-"):
        name = targets[0][1:].upper()
        sig = int(name) if name.isdigit() else getattr(signal, name if name.startswith("SIG") else "SIG" + name)
        targets = targets[1:]
    status = 0
    for t in targets:
        try:
            if t.startswith("%"):
                job = sh.jobs.find(t)
                if job is None:
                    raise ProcessLookupError
                os.killpg(job.pgid, sig)
                if sig in (signal.SIGTERM, signal.SIGKILL, signal.SIGINT, signal.SIGHUP):
                    os.killpg(job.pgid, signal.SIGCONT)      # a stopped job must run to die
            else:
                os.kill(int(t), sig)
        except (ProcessLookupError, ValueError):
            err(f"kill: {t}: no such job or process")
            status = 1
    return status


@builtin("help")
def help_(sh, argv):
    out("MyShell builtins: " + ", ".join(sorted(BUILTINS)) + "\n"
        "Syntax: pipes |, redirects < > >> 2> 2>&1 &>, && || ;, background &, ( subshells ),\n"
        "$VAR ${VAR:-default} $(command) $((math)), * ? [..] globs, '...' and \"...\" quoting.\n")
    return 0
