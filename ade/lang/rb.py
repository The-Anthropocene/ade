# id: ade.lang.rb
# what: Ruby reader: require_relative "x" is x.rb beside the file; require "a/b" is lib/a/b.rb, a/b.rb, test/a/b.rb or spec/a/b.rb when that file exists
# cmd: -
# reads: repo files named by .rb require lines
# writes: -
import posixpath
import re
from pathlib import Path

EXTS = (".rb",)
_REQ = re.compile(r"""^\s*(require_relative|require)\s*\(?\s*["']([^"']+)["']""", re.M)


def prepare(root, names):
    return Path(root)


def imports(name, text, state):
    deps = set()
    for kind, arg in _REQ.findall(text):
        if not arg.endswith(".rb"):
            arg += ".rb"
        if kind == "require_relative":
            cands = [posixpath.join(posixpath.dirname(name), arg)]
        else:
            cands = [posixpath.join(d, arg) for d in ("lib", "", "test", "spec")]
        for c in cands:
            p = posixpath.normpath(c)
            try:
                hit = p.split("/")[0] != ".." and p != name and (state / p).is_file()
            except OSError:
                hit = False
            if hit:
                deps.add(p)
                break
    return deps
