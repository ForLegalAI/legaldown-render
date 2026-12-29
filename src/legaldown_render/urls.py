"""Reading URLs the way the renderer needs to: which schemes a link may use
(§8.7), whether a file reference is a relative path within the document root
(§2.3), and how to quote one in a message.

The checks are syntactic, like the validator's (§2.3). They are shared by the
resolver, which decides what an image is, and by both writers, which decide
what a link is, so that the outputs agree.
"""
from __future__ import annotations

import posixpath
import re
import unicodedata
from urllib.parse import quote, unquote

#: The schemes a link's address may begin with, in any letter case (§8.7). Any other address, such as
#: ``javascript:...``, ``//host/page`` or ``terms.html``, is no link: the text is shown without it, and the validator
#: reports it (``link-address-invalid``), so that a document runs no code and opens no file on the reader's computer.
#: markdown-it's own ``validateLink`` is turned off in the builder, so that the resolver can see an image path that is
#: not relative (§2.3); this list is the gate, and both writers apply it to every link they make.
LINK_SCHEMES = frozenset({"http", "https", "mailto", "tel"})

_SCHEME_RE = re.compile(r"^([a-zA-Z][a-zA-Z0-9+.-]*):")
# What the WHATWG URL parser ignores before it reads a scheme: tabs and
# newlines anywhere, and C0 controls and spaces at either end. Checking the
# URL as a browser will read it means "java\tscript:" cannot slip through.
_URL_IGNORED_RE = re.compile(r"[\t\n\r]")
# A segment Windows reads as ``..``: it drops trailing dots and spaces (``.. ``, ``...``).
_PARENT_RE = re.compile(r"^\.\.[. ]*$")
_URL_TRIMMED = "".join(chr(code) for code in range(0x21))


def _as_read(url: str) -> str:
    """*url* as a browser reads it, before the scheme."""
    return _URL_IGNORED_RE.sub("", url).strip(_URL_TRIMMED)


def url_scheme(url: str) -> str | None:
    """The lower-cased scheme of *url* as a browser reads it, or None."""
    scheme = _SCHEME_RE.match(_as_read(url))
    return scheme.group(1).lower() if scheme else None


def is_link_target(href: str) -> bool:
    """True if a link to *href* is made: its scheme is one links may use (:data:`LINK_SCHEMES`), judged as a browser
    parses the URL. Both writers use this one predicate."""
    return url_scheme(href) in LINK_SCHEMES


def displayed_url(href: str) -> str:
    """*href* as the document wrote it, to show where a link has no text: the
    percent-encoding markdown-it added is undone (``a%20b`` reads ``a b``),
    unless that would show a control or format character."""
    url = href.strip()
    shown = unquote(url)
    return url if any(unicodedata.category(c) in ("Cc", "Cf") for c in shown) else shown


def printable(text: str) -> str:
    """*text*, a path or URL from a document, made safe to quote in a message:
    every control character (C0, C1, DEL), Unicode format character (bidi
    controls, zero-width, ...), and line or paragraph separator is written as
    ``\\xNN`` or ``\\uNNNN``, so that it cannot move the cursor, set a title,
    or start a line of its own on a terminal."""
    return "".join(_escaped(c) for c in text)


def _escaped(c: str) -> str:
    if unicodedata.category(c) not in ("Cc", "Cf") and c not in "\u2028\u2029":
        return c
    code = ord(c)
    return f"\\x{code:02x}" if code < 0x100 else f"\\u{code:04x}" if code < 0x10000 else f"\\U{code:08x}"


def is_empty_path(path: str) -> bool:
    """True if *path* names nothing: empty, or only what a browser ignores. As
    an image's source it would request the page itself."""
    return not _as_read(path)


def file_reference_problem(path: str, *, base: str | None = None, url: bool = False) -> str | None:
    """What is wrong with *path* as a file reference (§2.3), or None:

    * ``"not-relative"`` (``path-not-relative``): it has a URI scheme
      (``https://``, ``file://``, ``data:``), which includes a Windows drive
      path (``C:/x``, a scheme as far as a parser can tell), or starts with
      ``/`` (so also ``//host``), or has a backslash anywhere, which works on
      one operating system only, or a control character inside it (NUL, ESC, ...);
    * ``"outside-root"`` (``path-outside-root``): there is a document root
      (*base* is not None) and the path leaves it.

    *base* is the directory of the document relative to the root, ``/``-separated
    (``"."`` for a document at the root, ``"contracts/2025"``), or None where no
    root is configured: §2.3 defines no default root, so ``../shared/a.lgd`` is
    then valid. Both checks are lexical, as §2.3 says: nothing is resolved or
    read, so a symbolic link is not followed, and a path that does not exist is
    as good as any. An empty path names nothing and has no problem.

    How the path is read: ``.. ``, ``...`` and ``. `` with trailing dots and
    spaces are ``..`` and ``.``, as Windows reads them. What a browser ignores (tabs and newlines anywhere, control
    characters and spaces at either end: a YAML block scalar ends in a newline)
    is ignored. A control character left inside the path (NUL, ESC, ...) is not
    a file name a renderer can name safely, and is ``not-relative``. *url*
    says the path may be consumed as a URL (by a reader of attachment files), where percent-encoding counts as the
    character it encodes (``%2e%2e`` is ``..``, ``%2f`` a separator), once; a path in a document is a file name and is
    read as written, in which ``%2e%2e`` is a directory with that name."""
    read = _as_read(unquote(path) if url else path)
    if not read:
        return None
    if _SCHEME_RE.match(read) or read[0] == "/" or "\\" in read or any(unicodedata.category(c) == "Cc" for c in read):
        return "not-relative"
    if base is None:
        return None
    depth = 0 if base == "." else len([part for part in base.split("/") if part])
    for part in read.split("/"):
        if _PARENT_RE.match(part):
            depth -= 1
            if depth < 0:
                return "outside-root"
        elif part.rstrip(" ") not in ("", "."):
            depth += 1
    return None


def normalized_path(path: str) -> str:
    """*path*, a file reference that is not empty, normalized. A relative one stays relative: ``./a:b.lgd`` and
    ``x/../a:b.lgd`` are ``./a:b.lgd``, since ``a:b.lgd`` begins with a URI scheme (§2.3)."""
    normalized = posixpath.normpath(path)
    return f"./{normalized}" if _SCHEME_RE.match(normalized) and not _SCHEME_RE.match(path) else normalized


def rebased(path: str, directory: str) -> str:
    """*path*, an image's in a file of *directory* (relative to the document's; "" or "." for the document's own), as the
    document it is shown in must write it. One that is empty or not relative stays as it is."""
    if directory in ("", ".") or is_empty_path(path) or not is_relative_path(path):
        return path
    return f"{directory}/{path}"


def file_address(path: str) -> str:
    """The address of the file *path* names, percent-encoded so that it still names that file (§13.6): ``a%20b#1.png`` is
    ``a%2520b%231.png``."""
    return quote(path, safe="/:@&=+$,;!~*'()", errors="replace")


def is_relative_path(path: str) -> bool:
    """True if *path*, an image's, is a relative path (§2.3): see
    :func:`file_reference_problem`. A leading
    ``../`` is relative here: it is the containment rule, with a document root
    configured, that keeps a path within it."""
    return file_reference_problem(path) != "not-relative"
