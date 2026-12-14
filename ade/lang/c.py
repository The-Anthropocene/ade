# id: ade.lang.c
# what: C and C++ reader: "x.h" resolves from the including file's folder and its parents, then include/ folders; <x.h> only through include/ folders; a header also imports the one repo source with its stem
# cmd: -
# reads: -
# writes: -
import posixpath
import re

EXTS = (".c", ".h", ".cc", ".cpp", ".cxx", ".hpp", ".hh", ".hxx")
_SOURCES = (".c", ".cc", ".cpp", ".cxx")
_HEADERS = (".h", ".hpp", ".hh", ".hxx")
_INCLUDE = re.compile(r'^\s*#\s*include\s*(?:"([^"\n]+)"|<([^>\n]+)>)', re.M)


def prepare(root, names):
    files = {n for n in names if n.endswith(EXTS)}
    incs = set()
    for n in files:
        parts = n.split("/")[:-1]
        incs.update("/".join(parts[: i + 1]) for i, p in enumerate(parts) if p == "include")
    stems = {}
    for n in files:
        stem, ext = posixpath.splitext(posixpath.basename(n))
        if ext in _SOURCES:
            stems.setdefault(stem, []).append(n)
    return {"files": files, "incs": sorted(incs), "stems": stems}


def _find(base, rel, files):
    p = posixpath.normpath(posixpath.join(base, rel)) if base else posixpath.normpath(rel)
    return p if p in files else None


def _ancestors(folder):
    out = []
    while folder:
        out.append(folder)
        folder = posixpath.dirname(folder)
    return [*out, ""]


def imports(name, text, state):
    files, deps = state["files"], set()
    here = posixpath.dirname(name)
    for m in _INCLUDE.finditer(text):
        quoted, angled = m.groups()
        bases = [*_ancestors(here), *state["incs"]] if quoted else state["incs"]
        for b in bases:
            hit = _find(b, quoted or angled, files)
            if hit:
                deps.add(hit)
                break
    stem, ext = posixpath.splitext(posixpath.basename(name))
    if ext in _HEADERS and len(state["stems"].get(stem, ())) == 1:
        deps.update(state["stems"][stem])
    deps.discard(name)
    return deps
