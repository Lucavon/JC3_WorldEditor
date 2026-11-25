"""The one text editor of jc3mod.ini for the Python tools (docs/work-plans/installer.md IN-4).

Every edit is targeted: the file's text stays byte for byte except the lines that are set or added. Line endings are kept (\\r\\n stays
\\r\\n), comments stay, unknown keys and sections stay. The reading rules are the DLL's, which reads through GetPrivateProfile*: section and
key names ignore case, the first section of a name and the first key in it win, a line starting with ';' is a comment, and there are NO
inline comments (`paths=a;b` is the value "a;b"). GetPrivateProfileInt reads the leading digits, so `over_dlc=0 ; why` is 0; set_value
keeps such a tail when the old and the new value are both numbers.

Users: tools/setup/ini_plan.py (the installer's overview and merge), tools/modmerge/core.py ([dropzone] over_dlc), tools/editor/ini_world.py
([world_size]). The editor's own one-line edit (godot/editor/core/game_ini.gd, [editor_link] enabled) follows the same rules in GDScript.
"""
import re

_SEC_RX = re.compile(r"^[\s﻿]*\[([^\]]*)\]")      # (a UTF-8 byte order mark may sit before the first header)
_NUM_RX = re.compile(r"^[+-]?\d+(\.\d+)?$")
_TAIL_RX = re.compile(r"^(.*?)(\s*[;#].*)$")


def eol_of(text):
    return "\r\n" if "\r\n" in text else "\n"


def _key_rx(key):
    return re.compile(r"^(\s*" + re.escape(key) + r"\s*=[ \t]*)(.*?)([ \t]*)$", re.I)


def _locate(lines, section, key=None):
    """(header line, key line, first line after the section); -1 = absent. The first section of that name only."""
    want = section.strip().lower()
    rx = _key_rx(key) if key else None
    sec = at = -1
    end = len(lines)
    for i, raw in enumerate(lines):
        m = _SEC_RX.match(raw)
        if m:
            if sec >= 0:
                end = i
                break
            if m.group(1).strip().lower() == want:
                sec = i
        elif sec >= 0 and rx is not None and at < 0 and rx.match(raw.rstrip("\r")):
            at = i
    return sec, at, end


def has_section(text, section):
    return _locate(text.split("\n"), section)[0] >= 0


def get(text, section, key, default=None):
    """The key's value as the DLL's string reader sees it: everything after '=', trimmed, one pair of quotes removed."""
    lines = text.split("\n")
    _, at, _ = _locate(lines, section, key)
    if at < 0:
        return default
    v = _key_rx(key).match(lines[at].rstrip("\r")).group(2)
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        v = v[1:-1]
    return v


def get_int(text, section, key, default=0):
    """As GetPrivateProfileInt: the leading integer of the value, 0 when it has none, `default` when the key is absent."""
    v = get(text, section, key)
    if v is None:
        return default
    m = re.match(r"\s*([+-]?\d+)", v)
    return int(m.group(1)) if m else 0


def set_value(text, section, key, value, where="top", comment=()):
    """The text with [section] key=value and nothing else changed.

    A key that exists gets the new value on its own line (a `; note` after a number stays when the new value is a number too).
    A missing key is inserted under its section: where="top" right below the header (the rule of GameIni.with_enabled),
    where="end" after the section's last line, with `comment` (lines without the "; ") above it. A missing section is appended."""
    value = str(value)
    eol = eol_of(text)
    cr = "\r" if eol == "\r\n" else ""
    lines = text.split("\n")
    sec, at, end = _locate(lines, section, key)
    if at >= 0:
        raw = lines[at]
        had_cr = raw.endswith("\r")
        m = _key_rx(key).match(raw.rstrip("\r"))
        old, tail = m.group(2), ""
        t = _TAIL_RX.match(old)
        if t and _NUM_RX.match(t.group(1).strip()) and _NUM_RX.match(value.strip()):
            tail = t.group(2)
        lines[at] = m.group(1) + value + tail + m.group(3) + ("\r" if had_cr else "")
        return "\n".join(lines)
    new = ["; " + c + cr if c else ";" + cr for c in comment] + ["%s=%s%s" % (key, value, cr)]
    if sec >= 0:
        if where == "top":
            pos = sec + 1
        else:
            pos = end
            while pos > sec + 1 and lines[pos - 1].strip() == "":
                pos -= 1
            if pos == len(lines):                                   # the file ends inside this section, without a final newline
                if cr and not lines[-1].endswith("\r"):
                    lines[-1] += "\r"
                new[-1] = new[-1].rstrip("\r")
        lines[pos:pos] = new
        return "\n".join(lines)
    body = text if text == "" or text.endswith("\n") else text + eol
    return body + ("" if body == "" else eol) + "[%s]%s" % (section, eol) + "".join(l.rstrip("\r") + eol for l in new)


def parse(text):
    """The file as a model: [{name, line, comment, keys: [{key, value, line, comment}]}], in file order. A key's comment is the block of
    ';' lines right above it; a section's comment is the first such block after its header. Text before the first section is skipped."""
    out = []
    cur = None
    block = []
    for i, raw in enumerate(text.split("\n")):
        line = raw.rstrip("\r")
        s = line.strip()
        m = _SEC_RX.match(line)
        if m:
            cur = {"name": m.group(1).strip(), "line": i, "comment": None, "keys": []}
            out.append(cur)
            block = []
        elif cur is None:
            continue
        elif s.startswith(";") or s.startswith("#"):
            block.append(s[1:].strip())
        elif "=" in s:
            k, v = s.split("=", 1)
            if cur["comment"] is None:
                cur["comment"] = list(block)
            cur["keys"].append({"key": k.strip(), "value": v.strip(), "line": i, "comment": list(block)})
            block = []
        else:
            if block and cur["comment"] is None:
                cur["comment"] = list(block)
            block = []
    for s in out:
        if s["comment"] is None:
            s["comment"] = []
    return out


def section_block(text, section):
    """The section's lines as they stand (header to its last non-blank line), without line endings; [] when absent."""
    lines = text.split("\n")
    sec, _, end = _locate(lines, section)
    if sec < 0:
        return []
    while end > sec + 1 and lines[end - 1].strip() == "":
        end -= 1
    return [l.rstrip("\r") for l in lines[sec:end]]


def append_block(text, block):
    """The text with a section block (from section_block) appended after one blank line, in the text's own line endings."""
    eol = eol_of(text)
    body = text if text == "" or text.endswith("\n") else text + eol
    return body + ("" if body == "" else eol) + "".join(l + eol for l in block)


def decode(raw):
    """(text, codec). UTF-8 when the bytes are that, else Latin-1, which gives every byte back unchanged on encode. A UTF-16 file is
    refused: the edit rules here are byte rules."""
    if raw[:2] in (b"\xff\xfe", b"\xfe\xff"):
        raise ValueError("jc3mod.ini is saved as UTF-16; save it as UTF-8 or ANSI first")
    try:
        return raw.decode("utf-8"), "utf-8"
    except UnicodeDecodeError:
        return raw.decode("latin-1"), "latin-1"
