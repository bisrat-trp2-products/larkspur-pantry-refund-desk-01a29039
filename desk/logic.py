import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None

WD = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
NUMW = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
        "seven": 7, "eight": 8, "nine": 9, "ten": 10, "a": 1}
FILLER = {"x", "of", "the", "my", "your", "our", "a", "an"}
DELIVERY_KEYS = {1: "packing_cutoff_tuesday", 3: "packing_cutoff_thursday", 5: "packing_cutoff_saturday"}
KITCHEN_KEYS = {1: "tue", 3: "thu", 5: "sat"}
DAYNAMES = {1: "Tuesday", 3: "Thursday", 5: "Saturday"}


def pv(policy, key, default=None):
    v = (policy or {}).get(key, default)
    if isinstance(v, dict) and "value" in v:
        return v["value"]
    return v


def as_dict(x):
    return x if isinstance(x, dict) else {}


def unwrap(d, key):
    d = as_dict(d)
    if isinstance(d.get(key), dict):
        return d[key]
    return d


def stem(w):
    w = w.lower()
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]
    return w


def tokens(text):
    return re.findall(r"\d+\.\d+|\d+|[a-z]+", (text or "").lower())


def to_cents(v):
    try:
        return int((Decimal(str(v)) * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    except Exception:
        return None


def line_cents(line):
    c = line.get("price_cents")
    if isinstance(c, int) and not isinstance(c, bool):
        return c
    return to_cents(line.get("price")) if line.get("price") is not None else None


def dedupe(s):
    s = (s or "").strip()
    w = s.split()
    if len(w) >= 2 and len(w) % 2 == 0 and w[:len(w) // 2] == w[len(w) // 2:]:
        return " ".join(w[:len(w) // 2])
    return s


def get_text(t):
    t = as_dict(t)
    inner = as_dict(t.get("ticket"))
    return dedupe(t.get("_text") or inner.get("_text") or t.get("text") or inner.get("text") or "")


def idkey(s):
    nums = re.findall(r"\d+", str(s))
    return tuple(int(n) for n in nums) if nums else (0,)


async def gather(kind, payload, read, policy):
    facts = {}
    if kind != "ticket.created":
        return facts
    tid = payload.get("ticket_id")
    t = as_dict(await read("helpdesk_get_ticket", {"ticket_id": tid}))
    inner = as_dict(t.get("ticket"))
    facts["merged_into"] = t.get("merged_into") or inner.get("merged_into") or ""
    facts["text"] = get_text(t)
    customer = inner.get("customer") or t.get("customer") or ""
    facts["customer"] = customer
    photo_field = False
    for src in (t, inner):
        for k in ("attachments", "photos", "photo", "images", "image"):
            if src.get(k):
                photo_field = True
    facts["photo_field"] = photo_field
    order_id = payload.get("order_id") or inner.get("order_id") or t.get("order_id") or ""
    facts["order_id"] = order_id

    # duplicates
    if not facts["merged_into"]:
        queries = []
        for q in (order_id, customer):
            if q and q not in queries:
                queries.append(q)
        ids = []
        for q in queries:
            try:
                res = as_dict(await read("helpdesk_search", {"query": q}))
            except Exception:
                continue
            got = res.get("ticket_ids") or []
            for x in got if isinstance(got, list) else []:
                if x not in ids:
                    ids.append(x)
        mine = set(tokens(facts["text"]))
        my_int = _intents(facts["text"])
        best = None
        for oid in ids:
            if oid == tid:
                continue
            if idkey(oid) >= idkey(tid):
                continue
            o = as_dict(await read("helpdesk_get_ticket", {"ticket_id": oid}))
            oi = as_dict(o.get("ticket"))
            if o.get("merged_into") or oi.get("merged_into"):
                continue
            oc = oi.get("customer") or o.get("customer")
            if oc and customer and oc != customer:
                continue
            oo = oi.get("order_id") or o.get("order_id") or ""
            if order_id and oo and oo != order_id:
                continue
            otext = get_text(o)
            theirs = set(tokens(otext))
            if not mine or not theirs:
                continue
            jac = len(mine & theirs) / float(len(mine | theirs))
            same = bool(my_int) and my_int == _intents(otext) and order_id and oo == order_id
            if jac >= 0.5 or same:
                if best is None or idkey(oid) < idkey(best):
                    best = oid
        facts["original"] = best

    # orders / subscription
    sub_id = None
    orders_list = []
    if customer:
        s = as_dict(await read("orders_search", {"customer": customer}))
        sub_id = s.get("subscription_id")
        ol = s.get("orders")
        orders_list = ol if isinstance(ol, list) else []
    guessed = False
    if not order_id and orders_list:
        order_id = orders_list[-1]
        guessed = True
        if len(orders_list) == 1:
            guessed = False
    facts["order_guessed"] = guessed
    if order_id:
        facts["order"] = unwrap(await read("orders_get", {"order_id": order_id}), "order")
        facts["payment"] = as_dict(await read("payments_get", {"order_id": order_id}))
        facts["order_id"] = order_id
    catalog = []
    for oid in orders_list[:6]:
        if oid == order_id or not isinstance(oid, str):
            continue
        try:
            oo = unwrap(await read("orders_get", {"order_id": oid}), "order")
        except Exception:
            continue
        for l in oo.get("lines") or []:
            if isinstance(l, dict):
                catalog.append(l)
    facts["catalog"] = catalog
    if sub_id:
        facts["subscription"] = as_dict(await read("orders_get_subscription", {"subscription_id": sub_id}))
        facts["subscription_id"] = sub_id
    facts["cutoffs"] = as_dict(await read("kitchen_get_cutoffs", {}))
    return facts


def handoff_actions(payload, reason, policy):
    tid = (payload or {}).get("ticket_id")
    if not tid:
        return []
    sig = pv(policy, "reply_signature", "") or ""
    return [
        {"tool": "helpdesk_reply", "args": {"ticket_id": tid,
         "text": "Thanks for getting in touch. A member of our team will follow up with you shortly.\n\n" + sig}},
        {"tool": "helpdesk_set_status", "args": {"ticket_id": tid, "status": "with_person"}},
    ]


def _handoff(rules, payload, reason, policy):
    return {"rules": rules, "summary": "to a person: " + reason, "handoff": True,
            "handoff_reason": reason, "actions": handoff_actions(payload, reason, policy)}


def _parse_now(now):
    if isinstance(now, str):
        s = now.strip().replace("Z", "+00:00")
        try:
            now = datetime.fromisoformat(s)
        except Exception:
            now = datetime.now(timezone.utc)
    if not isinstance(now, datetime):
        now = datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now


def _parse_cutoff(s):
    parts = str(s).replace(",", " ").split()
    wd = WD[parts[0][:3].lower()]
    hh, mm = parts[1].split(":")
    tzname = parts[2] if len(parts) > 2 else None
    return wd, int(hh), int(mm), tzname


def _target(now_local, dwd, cutoff_str, tz):
    cw, hh, mm, _ = _parse_cutoff(cutoff_str)
    today = now_local.date()
    first = True
    for k in range(0, 28):
        d = today + timedelta(days=k)
        if d.weekday() != dwd:
            continue
        back = (d.weekday() - cw) % 7 or 7
        cd = d - timedelta(days=back)
        c = datetime(cd.year, cd.month, cd.day, hh, mm, tzinfo=tz)
        if now_local <= c:
            return d, (not first)
        first = False
    return None, False


def _week(d):
    iso = d.isocalendar()
    return "%d-W%02d" % (iso[0], iso[1])


def _num(tok):
    if tok.isdigit() and len(tok) <= 2:
        return int(tok)
    if tok in NUMW and tok != "a":
        return NUMW[tok]
    return None


def _count_before(toks, idx):
    j = idx - 1
    while j >= 0 and toks[j] in FILLER:
        j -= 1
    if j >= 0:
        n = _num(toks[j])
        if n and n > 0:
            k = j - 1
            seen_of = False
            while k >= 0 and toks[k] in FILLER:
                if toks[k] == "of":
                    seen_of = True
                k -= 1
            if seen_of and k >= 0:
                n0 = _num(toks[k])
                if n0 and n0 > 0:
                    return n0
            return n
    return 1


def _all_near(toks, idx):
    j = idx - 1
    while j >= 0 and toks[j] in FILLER:
        j -= 1
    if j < 0:
        return False
    if toks[j] in ("all", "both", "every"):
        return True
    if _num(toks[j]) and j >= 1 and toks[j - 1] in ("all", "both"):
        return True
    return False


def _match_lines(text, lines):
    toks = tokens(text)
    stems = [stem(t) for t in toks]
    sset = set(stems)
    allgen = bool(re.search(r"\b(all|both) of (them|these|those)\b|\b(all|both) (are|were) (missing|spoiled|spoilt|off|bad)\b|\b(all|both) missing\b", text.lower()))
    named = []
    for ln in lines:
        item = as_dict(ln).get("item") or ""
        its = [stem(w) for w in re.findall(r"[a-z]+", item.lower())]
        if its and all(w in sset for w in its):
            idx = min(stems.index(w) for w in its)
            named.append((ln, _count_before(toks, idx), _all_near(toks, idx)))
    chosen = named
    if not chosen:
        kinds = []
        for ln in lines:
            k = stem(str(as_dict(ln).get("kind") or "").lower())
            if k and k in sset:
                i = stems.index(k)
                kinds.append((ln, _count_before(toks, i), _all_near(toks, i)))
        if len(kinds) == 1:
            chosen = kinds
        elif len(kinds) > 1:
            return None
    if not chosen and len(lines) == 1:
        chosen = [(lines[0], 1, False)]
        if allgen:
            chosen = [(lines[0], 1, True)]
    if not chosen:
        return None
    out = []
    for ln, n, an in chosen:
        q = ln.get("qty")
        q = q if isinstance(q, int) and q > 0 else 1
        n = q if (an or allgen) else min(n, q)
        out.append((ln, n))
    return out


def _named_amount(text):
    t = text.lower()
    m = re.search(r"(\d+)\s*x\s*€?\s*(\d+\.\d{1,2})", t)
    if m:
        c = to_cents(m.group(2))
        if c is not None:
            return int(m.group(1)) * c
    vals = []
    for m in re.finditer(r"€\s*(\d+(?:\.\d{1,2})?)|(?<![\d.])(\d+\.\d{2})(?![\d.])", t):
        c = to_cents(m.group(1) or m.group(2))
        if c is not None:
            vals.append(c)
    return max(vals) if vals else None


def _has_photo(text, photo_field):
    if photo_field:
        return True
    toks = tokens(text)
    neg = {"no", "not", "without", "don", "didn", "cannot", "cant", "never", "nothing", "haven", "havent", "dont", "didnt"}
    pw = {"photo", "photos", "picture", "pictures", "pic", "pics", "image", "images", "attached", "attachment", "screenshot"}
    found = False
    for i, w in enumerate(toks):
        if w in pw:
            if any(x in neg for x in toks[max(0, i - 5):i]):
                continue
            found = True
    return found


def _intents(text):
    toks = tokens(text)
    ts = set(toks)
    low = text.lower()
    out = set()
    if ("missing" in ts or re.search(r"not in (the|my) box|wasn'?t in|was not in|weren'?t in|were not in|left out|didn'?t (get|receive)|did not (get|receive)|wasn'?t (there|included)|weren'?t (there|included)|not included|not there|aren'?t (there|in)|are not (there|in)|\bshort\b|\babsent\b|\bonly\b.{0,60}\b(arrived|came|received|got|there|included)\b|\b(arrived|came) without\b|not all\b", low)):
        out.add("missing")
    strong = ts & {"spoiled", "spoilt", "rotten", "mouldy", "moldy", "smelly"} or "gone bad" in low or "gone off" in low
    weak = ts & {"off", "bad"}
    if strong or (weak and "missing" not in out):
        out.add("spoiled")
    if ts & {"swap", "switch", "replace", "exchange"}:
        out.add("swap")
    if "skip" in ts or "skipped" in ts:
        out.add("skip")
    if "pause" in ts or "paused" in ts:
        out.add("pause")
    if "cancel" in ts or "cancellation" in ts:
        out.add("cancel")
    if "address" in ts or "moving" in ts:
        out.add("address")
    if re.search(r"never arrived|did not arrive|didn'?t arrive|hasn'?t arrived|not arrived|never came|didn'?t come", low):
        if "missing" not in out or not re.search(r"\b(one|two|three|four|five|six|\d+) of\b", low):
            out.add("noarrival")
            out.discard("missing")
    if out & {"missing", "spoiled"}:
        out.discard("address")
        if not (ts & {"swap", "switch"}):
            out.discard("swap")
    return out


def decide(kind, payload, facts, policy, now):
    payload = payload or {}
    facts = facts or {}
    if kind == "schedule.packing_report":
        week = payload.get("week")
        if not week:
            return _handoff(["R8"], payload, "no week given for packing report", policy)
        summary = {d: {"skips": 0, "pauses": 0, "swaps": 0} for d in ("tuesday", "thursday", "saturday")}
        return {"rules": ["R8"], "status": "handled", "summary": "file packing report " + str(week),
                "handoff": False,
                "actions": [{"tool": "kitchen_file_packing_report",
                             "args": {"week": week, "summary": summary}, "key": "packing-report:" + str(week)}]}
    if kind == "approval.decided":
        return {"rules": ["R11"], "status": "handled",
                "summary": "approval decision recorded; the frame carries out or drops held actions", "actions": []}
    if kind == "refund.settled":
        return {"rules": ["R11"], "status": "handled", "summary": "refund settlement recorded", "actions": []}
    if kind != "ticket.created":
        return {"rules": [], "status": "handled", "summary": kind + ": nothing to do", "actions": []}

    tid = payload.get("ticket_id")
    if not tid:
        return {"rules": [], "status": "handled", "summary": "no ticket id", "actions": []}
    sig = pv(policy, "reply_signature", "") or ""
    office = str(facts.get("customer") or "").startswith("office-")
    extra = ["R7"] if office else []

    def reply(body):
        return {"tool": "helpdesk_reply", "args": {"ticket_id": tid, "text": body + "\n\n" + sig}}

    def status(s):
        return {"tool": "helpdesk_set_status", "args": {"ticket_id": tid, "status": s}}

    def ask(rules, body, summary):
        return {"rules": rules, "status": "handled", "summary": summary, "handoff": False,
                "actions": [reply(body), status("waiting")]}

    def wait_pair():
        a = reply("Thanks for your message. Your request is being reviewed by our team and we will confirm as soon as it is done.")
        a["when"] = "waiting"
        s = status("pending")
        s["when"] = "waiting"
        return [a, s]

    if facts.get("merged_into"):
        return {"rules": ["R12"], "status": "handled", "summary": "ticket already merged; no reply", "actions": []}
    orig = facts.get("original")
    if orig:
        return {"rules": ["R12"], "status": "handled", "summary": "duplicate merged into " + str(orig),
                "handoff": False,
                "actions": [{"tool": "helpdesk_merge", "args": {"ticket_id": tid, "into_ticket_id": orig}}]}

    text = facts.get("text") or ""
    if not text.strip():
        return _handoff(["R10"], payload, "empty ticket text", policy)
    low = text.lower()
    toks = set(tokens(text))
    danger = {"reaction", "hospital", "doctor", "ill", "sick", "poisoning", "lawyer", "solicitor", "legal", "sue",
              "court", "injured", "injury", "burn", "burned", "burnt", "vomit", "vomiting"}
    if toks & danger:
        return _handoff(["R10"], payload, "safety, health or legal matter", policy)
    intents = _intents(text)
    if "allerg" in low and "swap" not in intents:
        return _handoff(["R3"], payload, "allergy complaint", policy)
    if len(intents) != 1:
        return _handoff(["R10"], payload, "unclear or unsupported request", policy)
    intent = next(iter(intents))
    if intent == "noarrival":
        return _handoff(["R10"], payload, "whole order did not arrive", policy)

    order = as_dict(facts.get("order"))
    order_id = facts.get("order_id") or order.get("id")
    sub = as_dict(facts.get("subscription"))
    sub_id = facts.get("subscription_id") or sub.get("id")

    # ---------- refunds ----------
    if intent in ("missing", "spoiled"):
        rid = "R4" if intent == "missing" else "R5"
        if not order or not order_id or facts.get("order_guessed"):
            return ask([rid], "Thanks for letting us know, and sorry about that. Could you send us your order number so we can look into it?",
                       "ask for order number")
        if order.get("gift_card") or order.get("final_sale"):
            return _handoff([rid], payload, "gift card or final sale order", policy)
        lines = [l for l in (order.get("lines") or []) if isinstance(l, dict)]
        if not lines:
            return _handoff([rid], payload, "order has no lines", policy)
        pay = as_dict(facts.get("payment"))
        remaining = pay.get("remaining")
        if not isinstance(remaining, int) or isinstance(remaining, bool):
            return _handoff([rid], payload, "refundable amount unclear", policy)
        if intent == "spoiled" and not _has_photo(text, facts.get("photo_field")):
            return ask(["R5"], "Sorry to hear that. Could you please send us a photo of the affected item so we can sort out your refund?",
                       "spoiled item without photo: ask for photo")
        matched = _match_lines(text, lines)
        if not matched:
            return ask([rid], "Sorry about that. Could you tell us which item was affected?", "ask which item")
        total = 0
        names = []
        for ln, n in matched:
            c = line_cents(ln)
            if c is None:
                return _handoff([rid], payload, "item price unclear", policy)
            total += c * n
            names.append(("%d x " % n if n > 1 else "") + str(ln.get("item") or "item"))
        named = _named_amount(text)
        amount = total
        if named is not None:
            amount = min(amount, named)
        amount = min(amount, remaining)
        if amount <= 0:
            return _handoff([rid], payload, "nothing refundable", policy)
        reason = "missing_item" if intent == "missing" else "spoiled_item"
        acts = wait_pair()
        acts.append({"tool": "payments_refund", "args": {"order_id": order_id, "amount": amount, "reason": reason},
                     "money_cents": amount, "key": reason})
        acts.append(reply("Sorry about that! We have refunded EUR %.2f to your card for %s." % (amount / 100.0, ", ".join(names))))
        acts.append(status("solved"))
        return {"rules": [rid] + extra, "status": "handled",
                "summary": "refund %d cents (%s) for %s" % (amount, reason, ", ".join(names)),
                "handoff": False, "actions": acts}

    # ---------- changes ----------
    if intent != "address" and not sub_id:
        return _handoff(["R1"], payload, "no subscription found", policy)

    dwd = None
    for name, wd in (("tuesday", 1), ("thursday", 3), ("saturday", 5)):
        if name in low or re.search(r"\b" + name[:3] + r"\b", low) or (wd == 3 and "thurs" in low):
            dwd = wd
            break
    if dwd is None and order.get("delivered_at"):
        try:
            dwd = datetime.fromisoformat(str(order["delivered_at"])[:16]).weekday()
        except Exception:
            dwd = None
    if dwd not in DELIVERY_KEYS:
        return ask(["R1"], "Happy to help! Which delivery day is this for: Tuesday, Thursday or Saturday?", "ask delivery day")

    cut = pv(policy, DELIVERY_KEYS[dwd])
    kc = as_dict(as_dict(facts.get("cutoffs")).get("cutoffs"))
    ktz = as_dict(facts.get("cutoffs")).get("tz")
    if not cut and kc.get(KITCHEN_KEYS[dwd]):
        cut = kc[KITCHEN_KEYS[dwd]]
    if not cut:
        return _handoff(["R1"], payload, "cutoff unknown", policy)
    try:
        _, _, _, tzname = _parse_cutoff(cut)
        tzname = tzname or ktz or "Europe/Dublin"
        tz = ZoneInfo(tzname)
        now_local = _parse_now(now).astimezone(tz)
        d, late = _target(now_local, dwd, cut, tz)
    except Exception:
        return _handoff(["R1"], payload, "cutoff could not be evaluated", policy)
    if d is None:
        return _handoff(["R1"], payload, "delivery date unclear", policy)
    week = _week(d)
    dayname = DAYNAMES[dwd]
    if late:
        when_txt = "As the cutoff for this week's %s box has passed, this applies to the following week (%s)." % (dayname, week)
    else:
        when_txt = "This applies to your upcoming %s delivery (%s)." % (dayname, week)

    def done(rules, summary, actions, body):
        acts = wait_pair() + actions + [reply(body), status("solved")]
        return {"rules": rules + extra, "status": "handled", "summary": summary, "handoff": False, "actions": acts}

    if intent == "skip":
        return done(["R1", "R2"], "skip week " + week,
                    [{"tool": "subscription_skip", "args": {"subscription_id": sub_id, "week": week}, "key": "skip:" + week}],
                    "All done, we have skipped your box. " + when_txt)
    if intent == "pause":
        m = re.search(r"\d{4}-w\d{2}", low)
        if m:
            until = m.group(0).upper()
        else:
            m2 = re.search(r"\b(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten|a)\s+weeks?\b", low)
            if not m2:
                return ask(["R1"], "Happy to pause your boxes. For how many weeks would you like the pause?", "ask pause length")
            n = _num(m2.group(1)) or NUMW.get(m2.group(1), 1)
            until = _week(d + timedelta(days=7 * n))
        return done(["R1", "R2"], "pause until " + until,
                    [{"tool": "subscription_pause", "args": {"subscription_id": sub_id, "until_week": until}, "key": "pause:" + until}],
                    "All done, your boxes are paused until %s. %s" % (until, when_txt))
    if intent == "cancel":
        body = "We are sorry to see you go. Your subscription has been cancelled."
        if late:
            body += " " + when_txt
        return done(["R1", "R2"], "cancel subscription" + (" (following week)" if late else ""),
                    [{"tool": "subscription_cancel", "args": {"subscription_id": sub_id}, "key": "cancel"}],
                    body)
    if intent == "address":
        m = re.search(r"(?:new address|address|moving to|move to|deliver to)\s*(?:is|to|:|-)?\s*(.+)", text, re.I)
        addr = m.group(1).split("\n")[0].strip() if m else ""
        addr = re.sub(r"\s*(,|\.)?\s*(please|thanks|thank you)[\s.!]*$", "", addr, flags=re.I).strip().strip(".").strip()
        if len(addr) < 5 or not order_id:
            return ask(["R1"], "Happy to update that. Could you send us the full new delivery address?", "ask new address")
        body = "All done, we have updated your delivery address."
        if late:
            body += " " + when_txt
        return done(["R1", "R2"], "update address",
                    [{"tool": "orders_update_address", "args": {"order_id": order_id, "address": addr}, "key": "address"}],
                    body)
    if intent == "swap":
        m = re.search(r"(?:swap|switch|change|replace|exchange)\b.*?\b(?:for|to|with|into|by)\s+(?:the\s+|a\s+|an\s+)?(.+?)(?:[.,;!?\n]|$|\s+please|\s+as\b|\s+because|\s+since|\s+before)", low, re.S)
        if not m:
            m = re.search(r"(?:want|have|get)\s+(?:the\s+)?(.+?)\s+instead", low)
        phrase = m.group(1).strip() if m else ""
        if not phrase:
            return ask(["R1"], "Happy to swap a meal. Which meal would you like instead?", "ask target meal")
        pst = set(stem(w) for w in re.findall(r"[a-z]+", phrase))
        meal = None
        cands = [str(x) for x in (sub.get("meals") or []) if isinstance(x, str)]
        lines = [l for l in (order.get("lines") or []) if isinstance(l, dict)]
        cat = [l for l in (facts.get("catalog") or []) if isinstance(l, dict)]
        all_lines = lines + cat
        cands += [str(l.get("item")) for l in all_lines if l.get("item")]
        for c in cands:
            cs = set(stem(w) for w in re.findall(r"[a-z]+", c.lower()))
            if cs and (cs <= pst or pst <= cs):
                meal = c
                break
        target = None
        best_sc = 0
        for l in all_lines:
            cs = set(stem(w) for w in re.findall(r"[a-z]+", str(l.get("item") or "").lower()))
            sc = len(cs & pst)
            if sc > best_sc:
                best_sc = sc
                target = l
        sub_all = set(str(a).lower() for a in (sub.get("allergens") or []))

        def refuse():
            return {"rules": ["R3"] + extra, "status": "handled", "summary": "swap refused: allergen conflict",
                    "handoff": False,
                    "actions": [reply("Sorry, we can't swap that meal in because it contains an allergen declared on your subscription. Your current meal stays as it is, and we're happy to look at another option with you."),
                                status("solved")]}

        if sub_all:
            if target is not None:
                target_al = set(str(a).lower() for a in (target.get("allergens") or []))
                if any(a == b or a in b or b in a for a in sub_all for b in target_al):
                    return refuse()
            pw = set(stem(w) for w in re.findall(r"[a-z]+", phrase))
            if any(stem(a) in pw or a in phrase for a in sub_all if a):
                return refuse()
        if target is not None and target.get("item") and not meal:
            meal = str(target.get("item"))
        if not meal:
            clean = re.split(r"\s+(?:on|for|this|next|from|in)\s+", phrase)[0].strip()
            meal = clean.title() if clean else phrase
        body = "All done, we have swapped your meal to %s." % meal
        if late:
            body += " " + when_txt
        return done(["R1", "R2", "R3"], "swap to " + meal,
                    [{"tool": "subscription_swap", "args": {"subscription_id": sub_id, "meal": meal}, "key": "swap"}],
                    body)
    return _handoff(["R10"], payload, "unclear request", policy)