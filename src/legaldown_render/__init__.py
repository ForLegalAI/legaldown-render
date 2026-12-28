"""legaldown-render — the reference renderer for LegalDown.

Render a LegalDown document to HTML or plain text. Section numbers,
cross-references, defined terms, and formatted values are generated at render
time, under a style template (§13.7)::

    from legaldown_render import render

    with open("contract.lgd", encoding="utf-8") as source:
        result = render(source.read(), format="html", style="default")
    for diagnostic in result.diagnostics:
        print(diagnostic.level, diagnostic.rule, diagnostic.message)
    with open("contract.html", "w", encoding="utf-8", newline="\n") as output:
        output.write(result.output)

Parsing and validation come from legaldown-validator; this package claims
"Render, one file" (§17.1). Exact coverage:
https://github.com/ForLegalAI/legaldown-render/blob/main/CONFORMANCE.md

``result.tree`` is the resolved render tree; its node types are public in
:mod:`legaldown_render.tree`, for a host that writes its own output format.
"""
from __future__ import annotations

from .api import RenderOptions, RenderResult, render, render_file
from .errors import DocumentError, InternalError, OptionsError, RenderError, RenderRefused, StyleError
from .style import Style, builtin_styles, dump_style, load_style
from .tree import RenderTree

__version__ = "0.11.0"

#: The LegalDown specification version this renderer targets.
SPEC_VERSION = "0.3"

#: What this renderer claims (§17.1), and for which files, in the form of ``legaldown.CAPABILITIES``.
CAPABILITIES: dict[str, str] = {"render": "one file"}

__all__ = [
    "__version__",
    "SPEC_VERSION",
    "CAPABILITIES",
    "render",
    "render_file",
    "RenderOptions",
    "RenderResult",
    "RenderTree",
    "Style",
    "StyleError",
    "load_style",
    "dump_style",
    "builtin_styles",
    "RenderError",
    "OptionsError",
    "DocumentError",
    "RenderRefused",
    "InternalError",
]
