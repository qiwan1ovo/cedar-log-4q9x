import sys
sys.dont_write_bytecode = True

import contextlib
import io
import runpy
import shutil
import subprocess
from unittest.mock import patch
from functools import lru_cache


@lru_cache(maxsize=1)
def command_entry(program):
    """Load only the program once. Each stage reopens its own trial files."""
    return runpy.run_path(str(program))["main"]


def run_cli(program, verb, source, scratch, publish, aliases=False):
    """Exercise the real parser and filesystem with fresh arguments and no Office process."""
    flags = ("--input", "--work", "--output") if aliases else ("--source", "--scratch", "--publish")
    args = [str(program), verb, flags[0], str(source), flags[1], str(scratch), flags[2], str(publish)]
    stdout, stderr = io.StringIO(), io.StringIO()
    lookup = shutil.which

    def without_office(name, *args, **kwargs):
        if name in ("soffice", "libreoffice", "soffice.com", "soffice.exe"):
            return None
        return lookup(name, *args, **kwargs)

    with patch.object(sys, "argv", args), patch.object(shutil, "which", without_office), \
            contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
        code = command_entry(program)()
    return subprocess.CompletedProcess(args, code, stdout.getvalue().encode(), stderr.getvalue().encode())
