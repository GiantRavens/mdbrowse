"""Classify stage: cheap page-shape verdict before any emission.

The manifest step — observe before you act. Signals are counts over the
capture bundle; no network, no DOM, milliseconds. The verdict (and its
confidence) travels with the document in front-matter, so downstream
consumers never re-derive what kind of thing they're holding.

Shapes:
  article  one dominant prose mass          -> prose emitter, regions demoted
  feed     run of link-led items (HN, blog index) -> one bullet per item
  page     mixed/unknown document           -> generic: everything, in order
  app      thin text, dense interactivity   -> classified refusal
  wall     nothing rendered at all          -> classified refusal (bot
           challenge / verification interstitial; the giveaway is a
           captcha-delivery iframe over an empty body — wsj.com's DataDome)
"""

import re
from dataclasses import dataclass, field


@dataclass
class Manifest:
    shape: str
    confidence: float
    signals: dict = field(default_factory=dict)


def visible_len(md: str) -> int:
    """Length of what a reader sees: link syntax reduced to its label, image
    syntax dropped. Raw md length lies — URLs (HN's tokenized hide-links!)
    dwarf the visible text."""
    t = re.sub(r"!\[[^\]]*\]\([^)]*\)", "", md)
    t = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", t)
    return len(t.strip())


def is_link_led(b: dict) -> bool:
    """A block whose visible text is essentially its link(s): a feed item."""
    links = b.get("links") or []
    if not links:
        return False
    vis = visible_len(b.get("md", ""))
    link_len = sum(len(l["text"]) for l in links)
    return vis > 0 and link_len / vis >= 0.6


def _row_cells(b: dict):
    """Positional per-cell markdown, present only in bundles captured since
    the walker learned tables (2.0.0a6). Older bundles fall through to the
    joined-md row path unchanged."""
    cells = b.get("cells")
    return cells if isinstance(cells, list) and cells else None


def _is_data_table(rows: list) -> bool:
    """Data table vs layout scaffolding: a real table announces itself with
    a header row, or repeats a regular >=2-column grid. Layout tables (HN
    story rows, spacer rows) have irregular cell counts and no headers."""
    if len(rows) < 2:
        return False
    counts = [len(_row_cells(b)) for b in rows]
    if max(counts) < 2:
        return False
    if rows[0].get("header"):
        return True
    return len(set(counts)) == 1


def data_table_ids(blocks: list) -> set:
    """`tbl` ids of the <table>s whose rows form a data table (the same test
    the emitter uses to render a pipe table). Their rows are cells of one
    grid, not repeated feed items, however link-heavy a column is: IANA's
    registries (2026 redesign) put a reference link in every row, which
    made each row read as link-led and the whole registry as a feed."""
    by_tbl = {}
    for b in blocks:
        if b.get("kind") == "row" and _row_cells(b) and b.get("tbl") is not None:
            by_tbl.setdefault(b["tbl"], []).append(b)
    return {tid for tid, rows in by_tbl.items() if _is_data_table(rows)}


def classify(bundle: dict) -> Manifest:
    doc = bundle["doc"]
    blocks = doc.get("blocks", [])

    prose_blocks = [b for b in blocks
                    if b.get("kind") in ("p", "quote")
                    and visible_len(b.get("md", "")) >= 120
                    and not is_link_led(b)]
    prose_chars = sum(visible_len(b.get("md", "")) for b in prose_blocks)
    grid_tables = data_table_ids(blocks)
    link_led = [b for b in blocks
                if b.get("kind") in ("p", "li", "row") and is_link_led(b)
                and not (b.get("kind") == "row" and b.get("tbl") in grid_tables)]
    total_text = sum(len(b.get("md", "")) + len(b.get("text", ""))
                     for b in blocks)
    main_text = sum(len(b.get("md", "")) + len(b.get("text", ""))
                    for b in blocks if b.get("landmark") == "main")
    main_share = main_text / max(1, total_text)
    interactive = doc.get("interactive", 0)

    # Coverage: how much of the page's rendered text did the walker
    # actually capture? A low ratio on a text-bearing page is the
    # walker-missed-content class (aria-hidden carousels, namespace
    # leaks) surfacing as a number instead of a captain's report.
    captured = sum(visible_len(b.get("md", "")) + len(b.get("text", ""))
                   for b in blocks)
    page_text = doc.get("textLen", 0)

    signals = {
        "blocks": len(blocks),
        "total_text": total_text,
        "coverage": round(captured / page_text, 2) if page_text else None,
        "prose_blocks": len(prose_blocks),
        "prose_chars": prose_chars,
        "link_led_blocks": len(link_led),
        "main_share": round(main_share, 2),
        "interactive": interactive,
        "anchors": doc.get("anchors", 0),
    }

    # A successful external adapter is already a classified substrate: its
    # process exit, structured parse, and non-empty output were validated
    # before this bundle existed. Browser wall heuristics (few characters,
    # few controls) do not apply to a concise API result.
    if bundle.get("meta", {}).get("backend") and blocks:
        signals["backend"] = bundle["meta"]["backend"]
        return Manifest("page", 0.8, signals)

    # Wall: a verification interstitial, or nothing rendered at all. A
    # silent one-line ghost is a lie; say what happened. A Cloudflare
    # "Just a moment…" that never cleared (walker.challenge) is a wall
    # even though it carries a few hundred chars of interstitial copy;
    # so is an empty body with a captcha iframe.
    cf = doc.get("challenge")
    if cf and total_text < 600:
        signals["challenge"] = cf
        return Manifest("wall", 0.9, signals)
    if total_text < 40 and doc.get("anchors", 0) <= 2 and interactive <= 2:
        challenge = [f for f in doc.get("iframes", [])
                     if re.search(r"captcha|challenge|datadome|perimeterx"
                                  r"|px-cloud|turnstile|cf-chl", f, re.I)]
        signals["challenge_iframes"] = challenge
        return Manifest("wall", 0.9 if challenge else 0.6, signals)

    # WAF hard-deny: a small page whose entire content IS the refusal — Akamai's
    # "Access Denied", Cloudflare "Attention Required", PerimeterX/HUMAN "Pardon our
    # interruption", a bare "Reference #<hex>" trace. No JS challenge to solve (so the
    # settle swap never fires), but not content either. The total_text gate keeps a
    # long article that merely mentions "access denied" from tripping it.
    if total_text < 1500:
        probe = ((doc.get("title") or "") + " " +
                 " ".join((b.get("text") or b.get("md") or "") for b in blocks[:6]))[:800].lower()
        if re.search(r"access denied|you don'?t have permission|request (was )?blocked|"
                     r"reference #\w|attention required|pardon our interruption|"
                     r"verify you are (a )?human|unusual traffic", probe):
            signals["deny"] = (doc.get("title") or "waf-deny")[:60]
            return Manifest("wall", 0.85, signals)

    # App: barely any document to speak of, lots of controls.
    if total_text < 400 and interactive > 20:
        return Manifest("app", 0.8, signals)

    # An article-grade prose mass overrides the feed count: news sites
    # bury the story under recommendation rails (foxnews: 49 link-led
    # blocks around 15 paragraphs), and encyclopedia articles carry
    # link-dense prose that reads as feed by block count alone (the
    # Wikipedia "Hacker News" article: 7 prose blocks, 2570 chars, 15
    # link-led). Prose CHARS is the honest separator — real feeds top
    # out near nasa-front's 1298; a page past 2000 is substance, not a
    # front. Keep a low block floor to exclude a single long blurb.
    buried_article = prose_chars >= 2000 and len(prose_blocks) >= 5

    # Feed: the page is substantially a run of link-led items.
    if (not buried_article
            and len(link_led) >= 15 and len(link_led) > 2 * len(prose_blocks)):
        conf = 0.9 if len(link_led) >= 25 else 0.7
        return Manifest("feed", conf, signals)

    # Article: a real prose mass dominates.
    if len(prose_blocks) >= 4 and total_text >= 1500:
        conf = 0.9 if (main_share > 0.5 or len(prose_blocks) >= 8) else 0.6
        return Manifest("article", conf, signals)

    return Manifest("page", 0.5, signals)
