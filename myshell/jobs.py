"""Job control: background jobs, Ctrl+Z, fg and bg.

A job is one pipeline. All its processes share a process group (pgid), so a signal can go to
the whole pipeline at once (killpg), and the terminal can be handed to it (tcsetpgrp): Ctrl+C
and Ctrl+Z from the keyboard then reach the job, not the shell.
"""
import os
import signal


class Job:
    def __init__(self, jid, pgid, pids, text):
        self.id, self.pgid, self.text = jid, pgid, text
        self.state = {pid: "running" for pid in pids}     # running | stopped | done
        self.codes = {}
        self.last_pid = pids[-1]
        self.notified = False

    def update(self, pid, status):
        if pid not in self.state:
            return False
        if os.WIFSTOPPED(status):
            self.state[pid] = "stopped"
        elif os.WIFCONTINUED(status) if hasattr(os, "WIFCONTINUED") else False:
            self.state[pid] = "running"
        else:
            self.state[pid] = "done"
            self.codes[pid] = os.WEXITSTATUS(status) if os.WIFEXITED(status) else 128 + os.WTERMSIG(status)
        return True

    @property
    def status(self):
        states = set(self.state.values())
        if "stopped" in states:
            return "Stopped"
        if "running" in states:
            return "Running"
        return "Done"

    @property
    def exit_code(self):
        return self.codes.get(self.last_pid, 0)

    def resume(self):
        for pid in self.state:
            if self.state[pid] == "stopped":
                self.state[pid] = "running"
        os.killpg(self.pgid, signal.SIGCONT)


class JobTable:
    def __init__(self):
        self.jobs = {}

    def add(self, pgid, pids, text):
        jid = max(self.jobs, default=0) + 1
        job = self.jobs[jid] = Job(jid, pgid, pids, text)
        return job

    def find(self, spec=None):
        """%n, a plain number, or nothing for the current (most recent) job."""
        if not self.jobs:
            return None
        if spec is None or spec in ("%", "%+", "%%"):
            return self.jobs[max(self.jobs)]
        try:
            return self.jobs.get(int(spec.lstrip("%")))
        except ValueError:
            return None

    def reap(self):
        """Collect any finished/stopped background processes without blocking."""
        while self.jobs:
            try:
                pid, status = os.waitpid(-1, os.WNOHANG | os.WUNTRACED)
            except ChildProcessError:
                return
            if pid == 0:
                return
            for job in self.jobs.values():
                if job.update(pid, status):
                    break

    def done_messages(self):
        msgs = []
        for jid in sorted(self.jobs):
            job = self.jobs[jid]
            if job.status == "Done":
                msgs.append(f"[{jid}]+  Done{'' if job.exit_code == 0 else f'({job.exit_code})'}    {job.text}")
                del self.jobs[jid]
        return msgs
