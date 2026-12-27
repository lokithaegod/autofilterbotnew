"""Automatic delivery only for prepared file plans, never ad clicks or arbitrary DMs."""
from helpers.store_selection import match, select


def ready_files(plan, received, ledger):
    """Require unambiguous one-to-one matches before publishing a batch."""
    if plan.get("series_pattern"):
        return None, "Direct season range requires manual preview"
    if any(r.get("state") == "pending" for r in ledger):
        return None, "Unconfirmed previous delivery. Reconcile ledger first"
    wanted = select(plan, ledger)
    if not wanted:
        return [], "Already delivered"
    matched = {}
    missing = 0
    for row in wanted:
        options = {item["uid"]:item for item in received
                   if match(row, item["name"], item["size"])}
        if not options:
            missing += 1
            continue
        if len(options) != 1:
            return None, "Ambiguous file match. Use manual preview"
        uid, item = next(iter(options.items()))
        if uid in matched:
            return None, "Overlapping file matches. Use manual preview"
        matched[uid] = dict(row, **{k:item[k] for k in ("name","size","uid","chat","mid")})
    if missing:
        return None, f"Waiting for source files ({len(wanted)-missing}/{len(wanted)})"
    picks = select(dict(plan, rows=list(matched.values())), ledger)
    return picks, f"{len(picks)} verified matches"
