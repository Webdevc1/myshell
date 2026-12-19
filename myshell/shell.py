"""The shell: run parsed command lines with fork/exec/pipe/dup2/waitpid.

A pipeline `a | b | c` becomes three child processes, connected by pipes:
    pipe() gives a read end and a write end; after fork(), the child running `a` dup2()s the
    write end onto its stdout, `b` dup2()s the read end onto its stdin, and so on. Every
    process closes the pipe ends it doesn't use, otherwise `b` would never see end-of-file.
    Then each child calls exec(), which replaces the Python program with `ls`, `grep`, ...
Redirections (`> file`, `2>&1`) are the same trick: open the file, dup2 it onto fd 1 or 2.
Builtins such as cd and export must run INSIDE the shell process (a child changing its own
directory wouldn't change the shell's), so a lone builtin runs in-process, with its
redirections applied to the shell's own fds and then undone.
"""
import os
import signal
import sys

from .expand import ExpansionError, Expander
from .jobs import JobTable
from .lexer import LexError, tokenize
from .parser import AndOr, Pipeline, Simple, Subshell, parse

POSIX = hasattr(os, "fork")


def out(text, fd=1):
    os.write(fd, text.encode())


def err(text):
    out(f"myshell: {text}\n", 2)


class ShellExit(Exception):
    def __init__(self, code):
        self.code = code


class Shell:
    def __init__(self, interactive=False, name="myshell", args=()):
        self.vars = dict(os.environ)
        self.exported = set(os.environ)
        self.vars.setdefault("PS1", "")
        self.last_status = 0
        self.last_bg_pid = None
        self.name, self.args = name, list(args)
        self.jobs = JobTable()
        self.aliases = {}
        self.history = []
        self.expander = Expander(self)
        self.interactive = interactive and POSIX and os.isatty(0)
        self.tty = 0
        if self.interactive:
            for sig in (signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU, signal.SIGQUIT):
                signal.signal(sig, signal.SIG_IGN)
            try:
                os.setpgid(0, 0)
            except OSError:
                pass
            self.pgid = os.getpgrp()
            try:
                os.tcsetpgrp(self.tty, self.pgid)
            except OSError:
                self.interactive = False
        from . import builtins
        self.builtins = builtins.BUILTINS

    # ---- entry points -------------------------------------------------------------------------
    def run_string(self, text):
        try:
            tree = parse(tokenize(text))
        except LexError as e:
            err(str(e))
            self.last_status = 2
            return 2
        return self.run_list(tree)

    def capture(self, text):
        """$(command): run it with stdout going into a pipe, return what it printed."""
        if not POSIX:
            import subprocess
            r = subprocess.run([sys.executable, "-m", "myshell", "-c", text], capture_output=True, text=True,
                               env=self.child_env({}))
            return r.stdout
        r, w = os.pipe()
        pid = os.fork()
        if pid == 0:
            try:
                os.close(r)
                os.dup2(w, 1)
                os.close(w)
                self.interactive = False
                self._reset_signals()
                status = self.run_string(text)
            except ShellExit as e:
                status = e.code
            except BaseException:
                status = 1
            os._exit(status)
        os.close(w)
        chunks = []
        while True:
            data = os.read(r, 65536)
            if not data:
                break
            chunks.append(data)
        os.close(r)
        _, status = os.waitpid(pid, 0)
        self.last_status = os.waitstatus_to_exitcode(status) if hasattr(os, "waitstatus_to_exitcode") else status >> 8
        return b"".join(chunks).decode(errors="replace")

    # ---- the tree ------------------------------------------------------------------------------
    def run_list(self, lst):
        status = self.last_status
        for andor, background in lst.items:
            if background:
                status = self.run_background(andor)
            else:
                status = self.run_andor(andor)
            self.last_status = status
        return status

    def run_andor(self, ao: AndOr):
        status = self.run_pipeline(ao.first)
        for op, pl in ao.rest:
            self.last_status = status
            if (op == "&&") == (status == 0):
                status = self.run_pipeline(pl)
        return status

    def run_background(self, ao: AndOr):
        pl = ao.first if not ao.rest else Pipeline([Subshell_from(ao)])
        return self.run_pipeline(pl, background=True)

    def run_pipeline(self, pl: Pipeline, background=False):
        try:
            if len(pl.commands) == 1 and not background and isinstance(pl.commands[0], Simple):
                status = self.run_simple_here(pl.commands[0])
                if status is not None:
                    return self._negate(pl, status)
            status = self.spawn(pl, background)
        except ExpansionError as e:
            err(str(e))
            status = 1
        return self._negate(pl, status)

    @staticmethod
    def _negate(pl, status):
        return (0 if status else 1) if pl.negate else status

    # ---- commands that run inside the shell process ---------------------------------------------
    def prepare(self, cmd: Simple):
        argv = self.expander.words(cmd.words)
        if argv and argv[0] in self.aliases:
            argv = self.aliases[argv[0]].split() + argv[1:]
        assigns = {name: self.expander.single(w) for name, w in cmd.assigns}
        return argv, assigns

    def run_simple_here(self, cmd: Simple):
        """Builtins and bare assignments. Returns None if the command must be forked instead."""
        argv, assigns = self.prepare(cmd)
        if not argv:
            self.vars.update(assigns)
            for name in assigns:
                if name in self.exported:
                    os.environ[name] = assigns[name]
            with self.redirected(cmd.redirects) as ok:
                return 0 if ok else 1
        fn = self.builtins.get(argv[0])
        if fn is None:
            if POSIX:
                cmd._prepared = (argv, assigns)
                return None
            return self.run_windows([cmd], [(argv, assigns)], background=False)
        with self.redirected(cmd.redirects) as ok:
            if not ok:
                return 1
            try:
                return fn(self, argv)
            except ExpansionError as e:
                err(str(e))
                return 1

    class _Redirected:
        def __init__(self, shell, redirects):
            self.shell, self.redirects, self.saved = shell, redirects, []

        def __enter__(self):
            try:
                self.saved = self.shell.apply_redirects(self.redirects, save=True)
                return True
            except OSError as e:
                err(f"{e.filename or ''}: {e.strerror}")
                return False

        def __exit__(self, *exc):
            for fd, copy in reversed(self.saved):
                os.dup2(copy, fd)
                os.close(copy)

    def redirected(self, redirects):
        return Shell._Redirected(self, redirects)

    def apply_redirects(self, redirects, save=False):
        saved = []
        for r in redirects:
            if r.op == "2>&1":
                fd, target = 2, 1
                if save:
                    saved.append((fd, os.dup(fd)))
                os.dup2(target, fd)
                continue
            path = self.expander.single(r.target)
            flags = {"<": os.O_RDONLY, ">": os.O_WRONLY | os.O_CREAT | os.O_TRUNC, "2>": os.O_WRONLY | os.O_CREAT | os.O_TRUNC,
                     "&>": os.O_WRONLY | os.O_CREAT | os.O_TRUNC, ">>": os.O_WRONLY | os.O_CREAT | os.O_APPEND,
                     "2>>": os.O_WRONLY | os.O_CREAT | os.O_APPEND}[r.op]
            new = os.open(path, flags, 0o644)
            fds = {"<": [0], ">": [1], ">>": [1], "2>": [2], "2>>": [2], "&>": [1, 2]}[r.op]
            for fd in fds:
                if save:
                    saved.append((fd, os.dup(fd)))
                os.dup2(new, fd)
            os.close(new)
        return saved

    def child_env(self, assigns):
        env = {k: v for k, v in self.vars.items() if k in self.exported}
        env.update(assigns)
        return env

    # ---- fork/exec ----------------------------------------------------------------------------------
    def spawn(self, pl: Pipeline, background):
        prepared = []
        for c in pl.commands:
            if isinstance(c, Simple):
                prepared.append(getattr(c, "_prepared", None) or self.prepare(c))
                if hasattr(c, "_prepared"):
                    del c._prepared
            else:
                prepared.append(None)
        if not POSIX:
            return self.run_windows(pl.commands, prepared, background)
        sys.stdout.flush()
        sys.stderr.flush()
        n, pids, pgid, prev_read = len(pl.commands), [], 0, None
        pipe_fds = []
        for i, cmd in enumerate(pl.commands):
            r = w = None
            if i < n - 1:
                r, w = os.pipe()
                pipe_fds += [r, w]
            pid = os.fork()
            if pid == 0:
                self._child(cmd, prepared[i], prev_read, w, pgid, background, pipe_fds)
            try:
                os.setpgid(pid, pgid or pid)          # done in both parent and child: no race
            except OSError:
                pass
            pgid = pgid or pid
            pids.append(pid)
            if prev_read is not None:
                os.close(prev_read)
            if w is not None:
                os.close(w)
            prev_read = r
        text = describe(pl)
        job = self.jobs.add(pgid, pids, text)
        if background:
            self.last_bg_pid = pids[-1]
            if self.interactive:
                out(f"[{job.id}] {pids[-1]}\n", 2)
            return 0
        return self.wait_foreground(job)

    def _reset_signals(self):
        for sig in (signal.SIGINT, signal.SIGTSTP, signal.SIGTTIN, signal.SIGTTOU, signal.SIGQUIT, signal.SIGCHLD):
            signal.signal(sig, signal.SIG_DFL)

    def _child(self, cmd, prepared, stdin_fd, stdout_fd, pgid, background, pipe_fds):
        status = 1
        try:
            os.setpgid(0, pgid)
            if self.interactive and not background:
                try:
                    os.tcsetpgrp(self.tty, os.getpgrp())
                except OSError:
                    pass
            self._reset_signals()
            if stdin_fd is not None:
                os.dup2(stdin_fd, 0)
            elif background and not self.interactive:
                pass
            if stdout_fd is not None:
                os.dup2(stdout_fd, 1)
            for fd in pipe_fds:
                try:
                    os.close(fd)
                except OSError:
                    pass
            self.interactive = False
            if isinstance(cmd, Subshell):
                self.apply_redirects(cmd.redirects)
                status = self.run_list(cmd.body)
                os._exit(status)
            argv, assigns = prepared
            self.apply_redirects(cmd.redirects)
            if not argv:
                os._exit(0)
            fn = self.builtins.get(argv[0])
            if fn is not None:
                os._exit(fn(self, argv))
            try:
                os.execvpe(argv[0], argv, self.child_env(assigns))
            except FileNotFoundError:
                err(f"{argv[0]}: command not found")
                os._exit(127)
            except PermissionError:
                err(f"{argv[0]}: permission denied")
                os._exit(126)
        except ShellExit as e:
            os._exit(e.code)
        except OSError as e:                  # a redirection failed, e.g. cat < missing.txt
            err(f"{e.filename or ''}: {e.strerror}")
        except BaseException as e:            # never let a child fall back into the shell's loop
            err(str(e))
        os._exit(status)

    def wait_foreground(self, job):
        try:
            while job.status == "Running":
                try:
                    pid, status = os.waitpid(-job.pgid, os.WUNTRACED)
                except ChildProcessError:
                    break
                except InterruptedError:
                    continue
                job.update(pid, status)
        finally:
            if self.interactive:
                try:
                    os.tcsetpgrp(self.tty, self.pgid)
                except OSError:
                    pass
        if job.status == "Stopped":
            out(f"\n[{job.id}]+  Stopped    {job.text}\n", 2)
            return 148
        del self.jobs.jobs[job.id]
        code = job.exit_code
        if code == 128 + signal.SIGINT and self.interactive:
            out("\n", 2)
        return code

    # ---- Windows: no fork, so subprocess does the plumbing (no job control) ----------------------------
    def run_windows(self, commands, prepared, background):
        import subprocess
        procs, prev = [], None
        for i, (cmd, prep) in enumerate(zip(commands, prepared)):
            if isinstance(cmd, Subshell):
                err("( ... ) subshells need a Unix system (use WSL)")
                return 2
            argv, assigns = prep
            last = i == len(commands) - 1
            stdout = subprocess.PIPE if not last else None
            stdin, stderr = prev, None
            files = []
            for r in cmd.redirects:
                if r.op == "2>&1":
                    stderr = subprocess.STDOUT
                    continue
                path = self.expander.single(r.target)
                mode = {"<": "rb", ">": "wb", "2>": "wb", "&>": "wb", ">>": "ab", "2>>": "ab"}[r.op]
                f = open(path, mode)
                files.append(f)
                if r.op == "<":
                    stdin = f
                elif r.op in (">", ">>"):
                    stdout = f
                elif r.op in ("2>", "2>>"):
                    stderr = f
                else:
                    stdout, stderr = f, subprocess.STDOUT
            try:
                p = subprocess.Popen(argv, stdin=stdin, stdout=stdout, stderr=stderr, env=self.child_env(assigns), shell=False)
            except FileNotFoundError:
                err(f"{argv[0]}: command not found")
                return 127
            if prev is not None and hasattr(prev, "close"):
                prev.close()
            prev = p.stdout
            procs.append(p)
        if background:
            self.last_bg_pid = procs[-1].pid
            return 0
        for p in procs:
            p.wait()
        return procs[-1].returncode

    # ---- interactive loop ------------------------------------------------------------------------------
    def prompt(self):
        cwd = os.getcwd()
        home = self.vars.get("HOME", "")
        if home and cwd.startswith(home):
            cwd = "~" + cwd[len(home):]
        mark = f"[{self.last_status}] " if self.last_status else ""
        user = self.vars.get("USER", self.vars.get("USERNAME", "me"))
        if os.isatty(1):
            return f"\001\033[2m\002{mark}\001\033[0m\033[1;32m\002{user}@myshell\001\033[0m\002:\001\033[1;34m\002{cwd}\001\033[0m\002$ "
        return f"{mark}{user}@myshell:{cwd}$ "

    def repl(self):
        try:
            import readline  # noqa: F401  (arrow keys and history, where available)
        except ImportError:
            pass
        rc = os.path.expanduser("~/.myshellrc")
        if os.path.exists(rc):
            self.run_string(open(rc).read())
        while True:
            if POSIX:
                self.jobs.reap()
                for msg in self.jobs.done_messages():
                    out(msg + "\n", 2)
            try:
                line = input(self.prompt())
                while True:
                    try:
                        tokenize(line)
                        parse(tokenize(line))
                        break
                    except LexError as e:
                        if not e.incomplete:
                            break
                        line += "\n" + input("> ")
            except EOFError:
                out("\n")
                return self.last_status
            except KeyboardInterrupt:
                out("\n")
                self.last_status = 130
                continue
            if not line.strip():
                continue
            self.history.append(line)
            try:
                self.run_string(line)
            except ShellExit as e:
                return e.code


def describe(pl):
    parts = []
    for c in pl.commands:
        if isinstance(c, Simple):
            parts.append(" ".join(w.text for w in c.words) or "(assignment)")
        else:
            parts.append("( ... )")
    return " | ".join(parts)


def Subshell_from(ao):
    from .parser import List
    return Subshell(List([(ao, False)]))
