#!/usr/bin/env python3
"""China supplier orders: filling a line in from what we already know.

A line added from Orders used to arrive almost empty and every detail was
tapped in by hand, although most of it is already written down somewhere:

  choice   what the customer picked at checkout (size, strap, logo, colour)
  history  the same watch on an earlier China order that was sent
  listing  the store listing's own specifications and tags
  order    the build fields on our order form
  title    words in the product name
  photo    what a vision model reads off the reference photo
  default  the usual buy, set once on the China orders page
  assumed  a plain inference when nothing above answered

That is also the order of trust. A better source is never overwritten by a
weaker one, and nothing a person has already picked is ever touched.

Everything filled in here is a suggestion, not a decision. Each field keeps
the name of the source that filled it until a person changes or confirms
it, and the staff page shows that mark, because a confident wrong strap is
exactly the mistake this tool exists to stop.

Stdlib only. The two outside calls (Shopify, the vision model) are passed in
by the caller, so the parsing and merging rules here can be unit-tested with
neither.
"""
import html
import json
import re

import china_lib

VISUAL = ("caseC", "caseFinish", "strap", "strapColour", "dialColour", "logo",
          "handsColour")
SOURCE_LABEL = {
    "choice": "customer chose this", "history": "same as last time",
    "listing": "from the store listing", "order": "from the order form",
    "title": "from the product name", "photo": "read from the photo",
    "default": "your default", "assumed": "assumed",
}
DEFAULT_KEYS = ("kind", "dial", "hands", "movement")
FIRST_DEFAULTS = {"kind": "Watch parts", "dial": "Included", "hands": "Included",
                  "movement": "Not included"}

_FAMILY_RE = re.compile(r"\b(NH[\s-]?3[4568]|NH[\s-]?70|VK[\s-]?6[13]|8285)\b", re.I)
_MM_RE = re.compile(r"\b(\d{2}(?:\.\d)?)\s*mm\b", re.I)
_SPEC_LABELS = (
    "Case & bracelet", "Case diameter", "Case back", "Water resistance", "Wrist size",
    "Lug width", "Dial", "Diameter", "Movement", "Thickness", "Glass", "Luminova",
    "Case", "Crown", "Bezel", "Lugs", "Bracelet", "Strap", "Weight", "Clasp")
_SPEC_RE = re.compile(
    r"(?:^|[\s.;])(" + "|".join(re.escape(x) for x in _SPEC_LABELS) + r")\s*:\s*", re.I)

_STRAP_WORDS = (
    ("jubilee", "Jubilee bracelet"), ("oysterflex", "Rubber strap"),
    ("oyster", "Oyster bracelet"), ("presidential", "Presidential bracelet"),
    ("president", "Presidential bracelet"), ("mesh", "Mesh bracelet"),
    ("fluororubber", "Rubber strap"), ("silicone", "Rubber strap"),
    ("rubber", "Rubber strap"), ("leather", "Leather strap"),
    ("nylon", "Fabric strap"), ("nato", "Fabric strap"), ("fabric", "Fabric strap"),
)
_STRAP_TAGS = (("strap-jubilee", "Jubilee bracelet"), ("strap-mesh", "Mesh bracelet"),
               ("strap-rubber", "Rubber strap"), ("strap-leather", "Leather strap"),
               ("strap-fabric", "Fabric strap"), ("strap-ceramic", "Ceramic bracelet"))
_CASE_WORDS = (("two tone rose gold", "Two-tone rose gold"), ("two-tone rose gold", "Two-tone rose gold"),
               ("two tone gold", "Two-tone gold"), ("two-tone gold", "Two-tone gold"),
               ("two tone", "Two-tone"), ("two-tone", "Two-tone"),
               ("rose gold", "Rose gold"), ("rosegold", "Rose gold"),
               ("yellow gold", "Gold"), ("stainless steel", "Silver"))
_COLOUR_TAGS = {"colour-black": "Black", "colour-blue": "Blue", "colour-brown": "Brown",
                "colour-green": "Green", "colour-ice-blue": "Ice blue",
                "colour-pink": "Pink", "colour-red": "Red", "colour-white": "White"}


def _family(text):
    m = _FAMILY_RE.search(text or "")
    if not m:
        return ""
    code = re.sub(r"[\s-]", "", m.group(1)).upper()
    return "NH34 GMT" if code == "NH34" else code


def _one_size(text):
    sizes = {s for s in _MM_RE.findall(text or "") if 26 <= float(s) <= 46}
    return (sizes.pop() + "mm") if len(sizes) == 1 else ""


def _strap(text):
    low = (text or "").lower()
    for word, value in _STRAP_WORDS:
        if word in low:
            return value
    return ""


def _case(text):
    low = (text or "").lower()
    for word, value in _CASE_WORDS:
        if word in low:
            return value
    return ""


def _cap(text):
    text = china_lib._text(text, 110)
    return text[:1].upper() + text[1:]


def from_title(title):
    """What the product name itself says. Deliberately conservative: a bare
    "gold" is as often the dial as the case, so only whole phrases count."""
    out = {}
    title = title or ""
    family = _family(title)
    if family:
        out["family"] = family
    size = _one_size(title)
    if size:
        out["size"] = size
    strap = _strap(title)
    if strap:
        out["strap"] = strap
    case = _case(title)
    if case and case != "Silver":
        out["caseC"] = case
    if re.search(r"\b(baguette|iced|moissanite)\b", title, re.I):
        out["caseFinish"] = "Diamond"
    return out


def listing_specs(description_html):
    """{label: value} from a listing's specification list. Newer listings use
    one <li> per line and older ones run the labels together in a paragraph,
    so this cuts on the known labels rather than on markup."""
    text = re.sub(r"(?i)</li>|<br\s*/?>|</p>|</h\d>", " \n ", description_html or "")
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    out = {}
    marks = list(_SPEC_RE.finditer(text))
    for i, m in enumerate(marks):
        end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
        value = text[m.end():end].split("\n")[0].strip(" .;")
        label = m.group(1).lower()
        if value and label not in out:
            out[label] = value
    out["_text"] = re.sub(r"\s+", " ", text)
    return out


def from_listing(product):
    """What the store listing says about the watch, whoever buys it."""
    out = {}
    specs = listing_specs(product.get("descriptionHtml"))
    tags = [str(t).lower() for t in product.get("tags") or []]
    whole = specs.get("_text", "")
    family = _family(specs.get("movement", "")) or _family(whole)
    if family:
        out["family"] = family
    size = _one_size(specs.get("case diameter") or specs.get("diameter") or "")
    if size:
        out["size"] = size
    for tag, value in _STRAP_TAGS:
        if tag in tags:
            out["strap"] = value
            break
    else:
        strap = _strap(specs.get("strap", ""))
        if strap:
            out["strap"] = strap
    dial = specs.get("dial")
    if dial:
        out["dialColour"] = _cap(dial.replace(" — ", ", ").replace(" – ", ", "))
    else:
        colours = [v for t, v in _COLOUR_TAGS.items() if t in tags]
        if len(colours) == 1:
            out["dialColour"] = colours[0]
    case = _case(product.get("title") or "")
    if case and case != "Silver":
        out["caseC"] = case
    return out


def steel_listing(product):
    """True when the listing describes a plain steel watch: stainless steel in
    the text and no gold wording or gold tag anywhere."""
    text = listing_specs(product.get("descriptionHtml")).get("_text", "").lower()
    tags = [str(t).lower() for t in product.get("tags") or []]
    title = (product.get("title") or "").lower()
    return ("stainless steel" in text and "style-gold-tone" not in tags
            and "gold" not in title and "pvd" not in text and "two tone" not in title)


def _option_field(name):
    """Which line field a store option decides, or ""."""
    name = str(name or "").strip().lower()
    if name.startswith("size"):
        return "size"
    if any(word in name for word in ("strap", "belt", "bracelet")):
        return "strap"
    if name.startswith("logo"):
        return "logo"
    if name in ("color", "colour", "case", "case color", "case colour"):
        return "caseC"
    return ""


def open_choices(product, options):
    """Fields the buyer has to choose and, on this order, did not.

    A listing that sells a watch in two sizes or with either logo says
    nothing about which one THIS customer wants. With a website order the
    checkout option answers it. Without one (an order typed in from
    WhatsApp under the store's name) the tags, the listing's default photo
    and another customer's earlier order are all confident and all wrong,
    so those fields are left for a person. Strap colour follows the strap
    and the case, so it stays open with them."""
    chosen = set(from_choice(options))
    out = set()
    for option in (product or {}).get("options") or []:
        values = {str(v).strip().lower() for v in option.get("values") or []}
        values.discard("default title")
        field = _option_field(option.get("name"))
        if field and len(values) > 1 and field not in chosen:
            out.add(field)
    if out & {"strap", "caseC"}:
        out.add("strapColour")
    return out


def from_choice(options):
    """What this customer picked at checkout: [{name, value}] from the order's
    own line item. The most specific fact there is, and it varies per order."""
    out = {}
    for option in options or []:
        field = _option_field(option.get("name"))
        value = str(option.get("value") or "").strip()
        low = value.lower()
        if not value or low == "default title":
            continue
        if field == "size":
            m = re.fullmatch(r"(\d{2}(?:\.\d)?)\s*(mm)?", low)
            if m:
                out["size"] = m.group(1) + "mm"
        elif field == "strap":
            strap = _strap(value)
            if strap:
                out["strap"] = strap
        elif field == "logo":
            if "tlco" in low or "tl.co" in low:
                out["logo"] = "TL.CO"
            elif "no logo" in low:
                out["logo"] = "No logo"
            elif "seiko" in low:
                out["logo"] = "SEIKO"
            else:
                out["logo"] = _cap(value.replace("'", ""))[:60]
        elif field == "caseC":
            out["caseC"] = _case(value) or _cap(value)[:60]
    return out


def from_history(conn, title, before_id=None):
    """The checked details of the same watch from the latest China order that
    was actually sent. Matched on the exact product name, so a custom order
    with a customer's name in its title never matches anything."""
    key = china_lib._text(title, 200).lower()
    if not key:
        return {}, ""
    for row in conn.execute(
            "SELECT l.id, l.spec_json, l.auto_json, c.id AS cid FROM china_lines l "
            "JOIN china_orders c ON c.id=l.china_order_id "
            "WHERE c.version > 0 AND c.status != 'cancelled' AND lower(l.title)=? "
            "ORDER BY l.id DESC LIMIT 5", (key,)):
        if before_id and int(row["id"]) >= int(before_id):
            continue
        spec = china_lib._json(row["spec_json"], {})
        if china_lib.missing(spec):
            continue
        return ({k: v for k, v in spec.items() if k in china_lib.FIELD},
                china_lib.code(row["cid"]))
    return {}, ""


# ------------------------------------------------------------------- photo
_PLAIN_WORDS = re.compile(r"[A-Za-z][A-Za-z ,&\-]{0,58}")
_LOGO_WORDS = re.compile(r"[A-Za-z0-9][A-Za-z0-9 .'&\-]{0,23}")
VISION_KEYS = ("case_colour", "case_finish", "strap_type", "strap_colour",
               "dial_colour", "dial_logo", "hands_colour")


def vision_prompt(count=1):
    what = "the attached photo" if count == 1 else f"the {count} attached photos"
    return (
        "You are reading a reference photo of a wristwatch so a parts order can be "
        f"filled in. Look only at {what}. Do not run any commands or read any files.\n\n"
        "Reply with ONE JSON object and nothing else, with exactly these keys:\n"
        '  "case_colour": one of "Silver", "Gold", "Rose gold", "Black", "Two-tone"\n'
        '  "case_finish": "Diamond" if the case or bezel is set with stones, else "Plain"\n'
        '  "strap_type": one of "Jubilee bracelet", "Oyster bracelet", '
        '"Presidential bracelet", "Mesh bracelet", "Rubber strap", "Leather strap", '
        '"Fabric strap"\n'
        '  "strap_colour": a few plain words, for example "silver" or "black"\n'
        '  "dial_colour": a few plain words, for example "black" or "ice blue, Arabic numerals"\n'
        '  "dial_logo": the brand name printed on the dial exactly as you read it, '
        'or "No logo" if the dial has none\n'
        '  "hands_colour": a few plain words, for example "silver" or "rose gold"\n\n'
        'Use "" for anything you cannot see clearly. Do not guess, and do not '
        "describe anything that is not in the photo.")


def parse_vision(reply):
    """The model's answer as line details, or {} if it is not usable."""
    data = None
    text = str(reply or "")
    for start in (i for i, ch in enumerate(text) if ch == "{"):
        try:
            data, _ = json.JSONDecoder().raw_decode(text[start:])
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict):
            break
        data = None
    if not isinstance(data, dict):
        return {}

    def word(key, pattern=_PLAIN_WORDS):
        # Plain colour words only. A photo can come from a customer, and text
        # in a photo can try to steer the model; anything that is not a few
        # ordinary words is dropped rather than shown or sent on.
        value = data.get(key)
        value = china_lib._text(value, 60) if isinstance(value, str) else ""
        return value if pattern.fullmatch(value) else ""

    out = {}
    case = word("case_colour")
    if case:
        wanted = case.lower()
        out["caseC"] = next((o for o in china_lib.FIELD["caseC"]["opts"]
                             if o.lower() == wanted), _cap(case))
    finish = word("case_finish").lower()
    if finish in ("plain", "diamond"):
        out["caseFinish"] = finish.capitalize()
    strap = word("strap_type")
    if strap:
        out["strap"] = _strap(strap) or _cap(strap)
    for src, dst in (("strap_colour", "strapColour"), ("dial_colour", "dialColour"),
                     ("hands_colour", "handsColour")):
        if word(src):
            out[dst] = _cap(word(src))
    logo = word("dial_logo", _LOGO_WORDS)
    low = logo.lower().replace(" ", "")
    # Only a name it actually read counts. "No logo" from a photo is as often
    # a small logo it could not make out, and the logo is not one to guess.
    if logo and low not in ("nologo", "none", "unknown"):
        out["logo"] = ("TL.CO" if low in ("tlco", "tl.co", "timelabs", "tl.c0") else
                       "SEIKO" if low == "seiko" else logo)
    return out


# ------------------------------------------------------------------- merge
def apply(spec, src, found, source):
    """Put `found` into every field of `spec` that is still empty, recording
    who filled it. Returns the keys it set."""
    done = []
    for key, value in found.items():
        if key in china_lib.FIELD and value and not spec.get(key):
            spec[key] = value
            src[key] = source
            done.append(key)
    return done


def assume(spec, src, steel=False, skip=()):
    """Last resort, for what no source answered."""
    if steel and not spec.get("caseC") and "caseC" not in skip:
        spec["caseC"], src["caseC"] = "Silver", "assumed"
    if not spec.get("caseFinish"):
        spec["caseFinish"], src["caseFinish"] = "Plain", "assumed"
    strap = spec.get("strap") or ""
    if ("bracelet" in strap.lower() and not spec.get("strapColour")
            and spec.get("caseC") and "strapColour" not in skip):
        spec["strapColour"], src["strapColour"] = spec["caseC"], "assumed"


def first_fill(conn, title, order_row, defaults, before_id=None):
    """Everything that can be filled the moment a line is created, with no
    network and no model: the order form's own fields, the product name, an
    earlier China order for the same watch, and the usual buy."""
    spec, src = {}, {}
    history, code = from_history(conn, title, before_id)
    if order_row:
        apply(spec, src, china_lib._prefill(order_row), "order")
    apply(spec, src, history, "history")
    apply(spec, src, from_title(title), "title")
    apply(spec, src, {k: v for k, v in (defaults or {}).items() if k in DEFAULT_KEYS},
          "default")
    return china_lib.clean_spec(spec), src, code


def second_fill(spec, src, product=None, options=None, vision=None, final=True):
    """The slow sources, run in the background: the store listing, the
    customer's own choice and the photo. `spec` and `src` are the line as it
    stands now; only empty fields are filled, except that the customer's
    choice replaces a weaker automatic value (never a person's)."""
    choice = from_choice(options)
    for key, value in choice.items():
        if spec.get(key) and src.get(key) and src[key] != "choice" and spec[key] != value:
            spec.pop(key)           # an automatic guess; the customer's pick wins
            src.pop(key, None)
    apply(spec, src, choice, "choice")
    # What the buyer must choose and did not is nobody's to guess: drop any
    # automatic value already there (an earlier order's, the product name's)
    # and keep every weaker source away from it. The order form's own field
    # and a person's pick both stay.
    unknown = open_choices(product, options)
    for key in unknown:
        if spec.get(key) and src.get(key) not in (None, "order", "choice"):
            spec.pop(key)
            src.pop(key, None)

    def known(found):
        return {k: v for k, v in found.items() if k not in unknown}

    if product:
        apply(spec, src, known(from_listing(product)), "listing")
    if vision:
        apply(spec, src, known(vision), "photo")
    if final:       # plain inference comes last, after the photo had its say
        assume(spec, src, steel=bool(product) and steel_listing(product), skip=unknown)
    return china_lib.clean_spec(spec), {k: v for k, v in src.items() if spec.get(k)}


# ----------------------------------------------------------------- shopify
_ORDER_Q = """query($id:ID!){ order(id:$id){ lineItems(first:30){ nodes{
  title variant{ selectedOptions{ name value } }
  product{ title tags descriptionHtml options{ name values } } } } } }"""
_PRODUCT_Q = """query($q:String!){ products(first:5, query:$q){ nodes{
  title tags descriptionHtml options{ name values } } } }"""


def lookup(order_row, title, graphql):
    """(product, chosen options) for a line, from the store. A website order
    is read from its own line items, so the options are this customer's; any
    other order is matched to a listing by its exact name, with no options."""
    title_key = (title or "").strip().lower()
    order_gid = str((order_row or {}).get("shopify_order_id") or "")
    if order_gid:
        if not order_gid.startswith("gid://"):
            order_gid = "gid://shopify/Order/" + order_gid
        data = graphql(_ORDER_Q, {"id": order_gid})
        data = data.get("data") or data
        items = ((data.get("order") or {}).get("lineItems") or {}).get("nodes") or []
        match = [i for i in items if (i.get("title") or "").strip().lower() == title_key]
        if not match and len(items) == 1:
            match = items
        if match and match[0].get("product"):
            options = ((match[0].get("variant") or {}).get("selectedOptions")) or []
            return match[0]["product"], options
    if not title_key:
        return None, []
    data = graphql(_PRODUCT_Q, {"q": 'title:"%s"' % title.replace('"', " ").strip()})
    data = data.get("data") or data
    for node in (data.get("products") or {}).get("nodes") or []:
        if (node.get("title") or "").strip().lower() == title_key:
            return node, []
    return None, []
