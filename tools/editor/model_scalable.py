"""Which vanilla models an entity's `scale` can resize (the build scales GeneralMK3-only meshes; objects_place.scalable).

  python tools/editor/model_scalable.py models/.../a.lod [models/.../b.lod ...]      -> {"ok": true, "scalable": {"<model>": true|false}}

Used by the editor's game place tool: the scatter brush gives a prop a random size only when the build can make it (a barrel cannot).
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
for p in (os.path.join(HERE, "..", "re"), HERE):
    if p not in sys.path:
        sys.path.insert(0, p)


def main(argv):
    from asset_closure import Store
    import objects_place as op
    try:
        store = Store(op.DB)
        print(json.dumps({"ok": True, "scalable": {m: op.scalable(store, m) for m in argv}}))
        return 0
    except Exception as e:  # noqa: BLE001  (the asset database busy / missing: say so, the editor then does not resize)
        print(json.dumps({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}))
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
