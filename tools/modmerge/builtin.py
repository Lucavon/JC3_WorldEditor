"""The adapters that ship with the merger: RTPC, property file, ADF, map blocks (M2); road graphs + train routes, SARC bundles +
.toc (M3). `install_all()` is idempotent. Order matters where claims overlap: `routes` (global/routes.routec) before `adf`."""
from . import adapters

_done = False


def install_all():
    global _done
    if _done:
        return
    _done = True
    from . import ad_tree, ad_adf, ad_maps, ad_graph, ad_sarc
    for m in (ad_graph, ad_sarc, ad_tree, ad_adf, ad_maps):
        m.install()


def builtin_names():
    return [a.name for a in adapters.registered()]
