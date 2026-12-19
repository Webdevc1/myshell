"""Job control needs a real terminal, so these tests drive the shell through a pseudo-terminal."""
import os
import sys
import time

import pytest

pytestmark = pytest.mark.skipif(not hasattr(os, "fork"), reason="job control needs a Unix system")


class Term:
    def __init__(self, root):
        import pty
        self.pid, self.fd = pty.fork()
        if self.pid == 0:
            os.environ.update(PYTHONPATH=str(root), PS1="", TERM="dumb", HOME="/tmp")
            os.execv(sys.executable, [sys.executable, "-m", "myshell"])
        self.buf = ""

    def read_until(self, text, timeout=5):
        end = time.time() + timeout
        while text not in self.buf:
            if time.time() > end:
                raise AssertionError(f"waited for {text!r}, got {self.buf[-400:]!r}")
            import select
            if select.select([self.fd], [], [], 0.1)[0]:
                try:
                    self.buf += os.read(self.fd, 4096).decode(errors="replace")
                except OSError:
                    break
        i = self.buf.index(text) + len(text)
        seen, self.buf = self.buf[:i], self.buf[i:]
        return seen

    def send(self, s):
        os.write(self.fd, s.encode())

    def close(self):
        try:
            os.kill(self.pid, 9)
            os.waitpid(self.pid, 0)
        except OSError:
            pass


@pytest.fixture
def term():
    from conftest import ROOT
    t = Term(ROOT)
    t.read_until("$ ")
    yield t
    t.close()


def test_ctrl_c_stops_the_command_not_the_shell(term):
    term.send("sleep 30\n")
    time.sleep(0.5)
    t0 = time.time()
    term.send("\x03")                                  # Ctrl+C
    term.read_until("$ ")
    assert time.time() - t0 < 3
    term.send("echo alive $?\n")
    assert "alive 130" in term.read_until("$ ")


def test_ctrl_z_fg_and_bg(term):
    term.send("sleep 30\n")
    time.sleep(0.5)
    term.send("\x1a")                                  # Ctrl+Z
    assert "Stopped" in term.read_until("$ ")
    term.send("jobs\n")
    assert "[1]+  Stopped  sleep 30" in term.read_until("$ ")
    term.send("bg\n")
    term.read_until("$ ")
    term.send("jobs\n")
    assert "Running" in term.read_until("$ ")
    term.send("kill %1\n")
    term.read_until("$ ")
    time.sleep(0.3)
    term.send("echo next\n")
    out = term.read_until("next\r\n")
    term.read_until("$ ")
    term.send("jobs\n")
    assert "sleep" not in term.read_until("$ ")


def test_fg_brings_a_job_back(term):
    term.send("sleep 0.8 &\n")
    term.read_until("$ ")
    term.send("fg\n")
    t0 = time.time()
    seen = term.read_until("$ ")
    assert "sleep 0.8" in seen and time.time() - t0 < 3
    term.send("jobs\n")
    assert "sleep" not in term.read_until("$ ")
