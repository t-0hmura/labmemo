import os
import shutil
import tempfile

FIXTURES = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures")


def workdir(prefix, short=False):
    """A temporary directory by its real path, as the tool prints paths (on macOS /var is /private/var).

    ``short`` puts it under /tmp when that is writable: the paths of a fixture count towards the characters
    the hook may inject, and the system temporary directory of macOS is some sixty characters deep."""
    base = "/tmp" if short and os.access("/tmp", os.W_OK) else None
    return os.path.realpath(tempfile.mkdtemp(prefix=prefix, dir=base))


def harness_copy():
    """A temporary copy of the fictional harness fixture, with @ROOT@ replaced by its path. Returns the root."""
    root = workdir("researchmem_h_", short=True)
    shutil.copytree(os.path.join(FIXTURES, "harness"), root, dirs_exist_ok=True)
    for dirpath, _, files in os.walk(root):
        for name in files:
            p = os.path.join(dirpath, name)
            with open(p, encoding="utf-8") as f:
                text = f.read()
            if "@ROOT@" in text:
                with open(p, "w", encoding="utf-8") as f:
                    f.write(text.replace("@ROOT@", root))
    return root
