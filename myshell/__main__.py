"""myshell                 interactive
   myshell -c "commands"   run commands and exit
   myshell script.sh args  run a script"""
import sys

from .shell import Shell, ShellExit


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["-c"]:
        sh = Shell(interactive=False, args=argv[2:])
        try:
            return sh.run_string(argv[1] if len(argv) > 1 else "")
        except ShellExit as e:
            return e.code
    if argv:
        sh = Shell(interactive=False, name=argv[0], args=argv[1:])
        try:
            return sh.run_string(open(argv[0]).read())
        except ShellExit as e:
            return e.code
    return Shell(interactive=True).repl()


if __name__ == "__main__":
    sys.exit(main())
