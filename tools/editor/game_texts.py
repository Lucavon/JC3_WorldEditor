"""The game's own (English) texts for string keys (UI round 3, R3-r2): `.stringlookup` tables are ADF files with, per language,
SortedPairs {Hash = hashlittle(key), TextOffset} into one shared Text blob; language 0 is English.

    python tools/editor/game_texts.py <key> [<key> ...]          # print each key's text and the table that holds it
    python tools/editor/game_texts.py --hud                       # write build/cache/text_hud.json (the HUD keys the schema offers)

Reads the game's archives through tools/re's Store (never writes them). The first lookup of a key not in the usual tables scans every
.stringlookup the community file lists name (~1,200 files, about a minute).
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
WS = os.path.normpath(os.path.join(HERE, "..", ".."))
sys.path.insert(0, os.path.join(WS, "tools", "re"))

LIKELY = ("global/revolution.stringlookup", "global/settlement_hud.stringlookup", "global/region_1_global.stringlookup",
          "global/region_2_global.stringlookup", "global/region_3_global.stringlookup", "ui/ui_localization.stringlookup")
HUD_KEYS = ("hud_warning_fow", "hud_warning_fow_region_2", "hud_warning_fow_region_3", "hud_warning_fow_region_4")
OUT = os.path.join(WS, "build", "cache", "text_hud.json")


def _all_tables():
    from asset_catalog import filelist_names
    return sorted({line for line in filelist_names() if line.endswith(".stringlookup") and not line.startswith("editor/")})


def _english(data):
    """{hash: text} of language 0 of one .stringlookup's bytes."""
    import tempfile
    import avadf
    from avadf import decode_instance
    with tempfile.NamedTemporaryFile(suffix=".stringlookup", delete=False) as f:
        f.write(data)
        p = f.name
    try:
        adf = avadf.load(p)
        v = decode_instance(adf, adf.instances[0], adf.type_library())
    finally:
        os.remove(p)
    t = v["Text"]
    blob = bytes(t.data) if t.data is not None else bytes(x & 0xFF for x in t)
    return {pp["Hash"]: blob[pp["TextOffset"]:blob.index(b"\0", pp["TextOffset"])].decode("utf-8", "replace")
            for pp in v["Languages"][0]["SortedPairs"]}


def lookup(keys):
    """{key: {"text", "table"}} for the keys found (the likely tables first, then every table)."""
    from asset_catalog import hashlittle
    import region_place
    st = region_place.store()
    want = {hashlittle(k.encode()): k for k in keys}
    out = {}
    for tables in (LIKELY, None):
        for f in tables if tables is not None else _all_tables():
            if len(out) == len(want):
                return out
            try:
                _, _, data = st.read(f)
            except Exception:
                continue
            if not data or not any(h.to_bytes(4, "little") in data for h in want if want[h] not in out):
                continue
            for h, text in _english(data).items():
                if h in want and want[h] not in out:
                    out[want[h]] = {"text": text, "table": f}
    return out


def main(argv):
    if argv[:1] == ["--hud"]:
        found = lookup(HUD_KEYS)
        os.makedirs(os.path.dirname(OUT), exist_ok=True)
        with open(OUT, "w", encoding="utf-8", newline="\n") as f:
            json.dump(found, f, indent=1, ensure_ascii=False)
        print("%s: %d of %d keys" % (OUT, len(found), len(HUD_KEYS)))
        return
    if not argv:
        raise SystemExit(__doc__)
    for k, v in lookup(argv).items():
        print("%s = %s  (%s)" % (k, v["text"], v["table"]))


if __name__ == "__main__":
    main(sys.argv[1:])
