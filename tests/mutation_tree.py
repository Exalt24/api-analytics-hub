"""Runs a fault script on a copy of the tree.

A fault script writes faults into source files and puts the old bytes back. Run on the working tree that undoes any edit made while it ran (it happened:
a committed fix was written over by the copy a run had taken before it), and a test run or a server started beside it can load a planted fault. So each
script hands its work to `run`, which copies the tree git knows about (committed or not) and runs the script there. CI checks out a tree that nothing else
uses, so it runs in place, and so does `--check-targets`, which writes nothing.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Callable

#: Set for the run inside the copy, which must not copy itself again.
INSIDE = "MUTATION_TREE_COPY"
#: The longest a whole fault script is let run. The longest one runs the whole suite twice and once per fault.
LIMIT = 6 * 3600


def copy_tree(root: Path, to: Path) -> None:
    """Every file git tracks or would add, as it is on disk now. Ignored files (the virtualenv, node_modules, builds) stay behind."""
    listed = subprocess.run(["git", "-C", str(root), "ls-files", "-z", "--cached", "--others", "--exclude-standard"], capture_output=True, check=True, timeout=120).stdout
    for name in filter(None, listed.decode("utf-8").split("\0")):
        source = root / name
        if source.is_file():
            (to / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, to / name)


def run(main: Callable[[], int], script: str, root: Path | None = None) -> int:
    """`main()` of the fault script at `script`, on a copy of the tree under `root` (by default the folder above the script's own)."""
    if os.environ.get(INSIDE) or os.environ.get("CI") or "--check-targets" in sys.argv:
        return main()
    here = Path(script).resolve()
    root = root or here.parents[1]
    with tempfile.TemporaryDirectory(prefix="mutants-", ignore_cleanup_errors=True) as tmp:
        copy_tree(root, Path(tmp))
        print("faults are planted in a copy of the tree, so the files here are not touched", flush=True)
        return subprocess.call([sys.executable, str(Path(tmp) / here.relative_to(root)), *sys.argv[1:]], cwd=tmp, env={**os.environ, INSIDE: "1"}, timeout=LIMIT)
