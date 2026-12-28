"""A tiny Markdown-to-HTML renderer for untrusted notes.

Every piece of text is HTML-escaped before any tag is added, and the tags added here never
carry attributes. So note content cannot create elements, links, images or event handlers.
"""
import html
import re


def inline(text: str) -> str:
    out = []
    for index, part in enumerate(re.split(r"`([^`]*)`", text)):
        safe = html.escape(part, quote=True)
        if index % 2:
            out.append(f"<code>{safe}</code>")
        else:
            out.append(re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe))
    return "".join(out)


def render(markdown: str) -> str:
    out: list[str] = []
    open_tag = ""  # "ul", "ol" or "blockquote"
    code: list[str] | None = None

    def switch(tag: str) -> None:
        nonlocal open_tag
        if tag != open_tag:
            if open_tag:
                out.append(f"</{open_tag}>")
            if tag:
                out.append(f"<{tag}>")
            open_tag = tag

    for line in markdown.splitlines():
        if line.lstrip().startswith("```"):
            if code is None:
                switch("")
                code = []
            else:
                out.append(f"<pre><code>{html.escape(chr(10).join(code))}</code></pre>")
                code = None
            continue
        if code is not None:
            code.append(line)
        elif match := re.match(r"(#{1,4})\s+(.*)", line):
            switch("")
            level = len(match[1]) + 1
            out.append(f"<h{level}>{inline(match[2])}</h{level}>")
        elif match := re.match(r"\s*[-*]\s+(.*)", line):
            switch("ul")
            out.append(f"<li>{inline(match[1])}</li>")
        elif match := re.match(r"\s*\d+\.\s+(.*)", line):
            switch("ol")
            out.append(f"<li>{inline(match[1])}</li>")
        elif line.startswith(">"):
            switch("blockquote")
            out.append(f"<p>{inline(line[1:].strip())}</p>")
        elif line.strip():
            switch("")
            out.append(f"<p>{inline(line.strip())}</p>")
        else:
            switch("")
    if code is not None:
        out.append(f"<pre><code>{html.escape(chr(10).join(code))}</code></pre>")
    switch("")
    return "\n".join(out)
