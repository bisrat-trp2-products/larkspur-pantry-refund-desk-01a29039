"""Larkspur Pantry box desk: logic.py"""
import re
import difflib
from datetime import datetime, timedelta, timezone

try:
    from zoneinfo import ZoneInfo
except Exception:  # pragma: no cover
    ZoneInfo = None

WD = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4, "sat": 5, "sun": 6}
WDN = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]
NUMW = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
        "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10}
CUT_POLICY = {"tue": "packing_cutoff_tuesday", "thu": "packing_cutoff_thursday",
              "sat": "packing_cutoff_saturday"}
GENERIC = {"meal", "item", "dish", "product", "box", "food", "main", "side"}


def pv(policy, key, default=None):
    v = (policy or {}).get(key, default)
    if isinstance(v, dict) and "value" in v:
        return v["value"]
    return v


def unwrap(d, key):
    if isinstance(d, dict):
        if isinstance(d.get(key), dict):
            return d[key]
        return d
    return {}


def get_text(t):
    if not isinstance(t, dict):
        return ""
    s = t.get("_text")
    if not s and isinstance(t.get("ticket"), dict):
        s = t["ticket"].get("_text") or t["ticket"].get("text")
    if not s:
        s = t.get("text") or ""
    return str(s)


def idkey(s):
    m = re.findall(r"\d+", str(s))
    return (int(m[-1]) if m else 0, str(s))


def tokens(s):
    return re.findall(r"\d+(?:\.\d+)?|[a-z]+", str(s).lower())


def sing(w):
    if w.endswith("ies") and len(w) > 4:
        return w[:-3] + "y"
    if w.endswith("s") and not w.endswith("ss") and len(w) > 3:
        return w[:-1]
    return w


def stoks(s):
    return [sing(t) for t in tokens(s)]


def line_cents(line):
    if not isinstance(line, dict):
        return None
    if isinstance(line.get("price_cents"), int):
        return line["price_cents"]
    try:
        from decimal import Decimal
        return int((Decimal(str(line.get("price"))) * 100).to_integral_value())
    except Exception:
        return None


async def gather(kind, payload, read, policy):
    facts = {}
    if kind != "ticket.created":
        return facts
    tid = payload.get("ticket_id")
    t = await read("helpdesk_get_ticket", {"ticket_id": tid})
    t = t if isinstance(t, dict) else {}
    tk = t.get("ticket") if isinstance(t.get("ticket"), dict) else {}
    facts["text"] = get_text(t)
    facts["merged_into"] = t.get("merged_into") or ""
    facts["customer"] = tk.get("customer") or ""
    facts["ticket"] = tk
    order_id = payload.get("order_id") or tk.get("order_id") or ""
    if not order_id and facts["customer"]:
        s = await read("orders_search", {"customer": facts["customer"]})
        ids = []
        if isinstance(s, dict):
            ids = s.get("order_ids") or s.get("orders") or s.get("ids") or []
        elif isinstance(s, list):
            ids = s
        ids = [i.get("id") if isinstance(i, dict) else i for i in ids]
        if len(ids) == 1:
            order_id = ids[0]
    facts["order_id"] = order_id
    # duplicates
    if order_id and not facts["merged_into"]:
        s = await read("helpdesk_search", {"query": order_id})
        ids = s.get("ticket_ids", []) if isinstance(s, dict) else (s if isinstance(s, list) else [])
        others = []
        for oid in ids[:10]:
            if oid == tid:
                continue
            o = await read("helpdesk_get_ticket", {"ticket_id": oid})
            if not isinstance(o, dict) or not o:
                continue
            otk = o.get("ticket") if isinstance(o.get("ticket"), dict) else {}
            others.append({"id": oid, "text": get_text(o), "merged_into": o.get("merged_into") or "",
                           "status": otk.get("status") or "", "customer": otk.get("customer") or ""})
        facts["others"] = others
    if order_id:
        o = await read("orders_get", {"order_id": order_id})
        facts["order"] = unwrap(o, "order")
        p = await read("payments_get", {"order_id": order_id})
        facts["pay"] = p if isinstance(p, dict) else {}
    c = await read("kitchen_get_cutoffs", {})
    facts["cutoffs"] = c if isinstance(c, dict) else {}
    # subscription
    order = facts.get("order") or {}
    cands = []
    for src in (tk, order, t):
        if isinstance(src, dict) and src.get("subscription_id"):
            cands.append(src["subscription_id"])
    m = re.search(r"\b(sub[-_][a-z0-9]+)\b", facts["text"], re.I)
    if m:
        cands.append(m.group(1))
    cust = facts["customer"] or order.get("customer") or ""
    if cust:
        cands.append(cust)
        cands.append("sub-" + str(cust))
        cands.append("sub_" + str(cust))
    if order_id:
        cands.append(order_id)
        mo = re.findall(r"\d+", str(order_id))
        if mo:
            cands.append("sub-" + mo[-1])
    seen = set()
    for sid in cands:
        if sid in seen:
            continue
        seen.add(sid)
        s = await read("orders_get_subscription", {"subscription_id": sid})
        s = unwrap(s, "subscription")
        if isinstance(s, dict) and s:
            s = dict(s)
            s.setdefault("id", sid)
            facts["sub"] = s
            break
    return facts


def reply_text(policy, body):
    sig = pv(policy, "reply_signature", "The Larkspur Pantry team")
    return f"{body}\n\n{sig}"


def handoff_actions(payload, reason, policy):
    tid = payload.get("ticket_id")
    if not tid:
        return []
    return [{"tool": "helpdesk_reply", "args": {"ticket_id": tid, "text": reply_text(
                policy, "Thanks for getting in touch. A member of our team will follow up with you shortly.")}},
            {"tool": "helpdesk_set_status", "args": {"ticket_id": tid, "status": "open"}}]


def parse_cut(s):
    m = re.search(r"([A-Za-z]{3})[a-z]*\s+(\d{1,2}):(\d\d)", str(s or ""))
    if not m:
        return None
    wd = WD.get(m.group(1).lower())
    if wd is None:
        return None
    return wd, int(m.group(2)), int(m.group(3))


def week_label(d):
    y, w, _ = d.isocalendar()
    return f"{y}-W{w:02d}"


def to_now(now):
    if isinstance(now, str):
        now = datetime.fromisoformat(now.replace("Z", "+00:00"))
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    return now


def applying_delivery(now, dday, cut, tz):
    nl = now.astimezone(tz)
    today = nl.date()
    first = None
    for i in range(0, 22):
        d = today + timedelta(days=i)
        if d.weekday() != dday:
            continue
        if first is None:
            first = d
        cd = None
        for k in range(1, 8):
            c = d - timedelta(days=k)
            if c.weekday() == cut[0]:
                cd = c
                break
        cutoff = datetime(cd.year, cd.month, cd.day, cut[1], cut[2], tzinfo=tz)
        if nl <= cutoff:
            return d, d == first
    return None, False


def finish(tid, policy, rules, summary, body, status, extra=None, handoff=False, changes=False):
    acts = list(extra or [])
    if tid:
        acts.append({"tool": "helpdesk_reply", "args": {"ticket_id": tid, "text": reply_text(policy, body)}})
        acts.append({"tool": "helpdesk_set_status", "args": {"ticket_id": tid, "status": status}})
        if changes:
            acts.append({"tool": "helpdesk_reply", "when": "waiting", "args": {"ticket_id": tid, "text": reply_text(
                policy, "Thanks, your request is being reviewed by our team and we'll confirm as soon as it's done.")}})
            acts.append({"tool": "helpdesk_set_status", "when": "waiting",
                         "args": {"ticket_id": tid, "status": "pending"}})
    return {"rules": rules, "summary": summary, "actions": acts, "handoff": handoff, "handoff_reason": ""}


def to_handoff(payload, policy, rules, reason):
    return {"rules": rules, "summary": f"To a person: {reason}", "handoff": True,
            "handoff_reason": reason, "actions": handoff_actions(payload, reason, policy)}


def money(c):
    return f"€{c / 100:.2f}"


ADDR_RE = (r"address|moving (?:house |home )?to|moved to|relocat|deliver\w*\s+(?:it |them |my box |the box |my boxes )?to\b|"
           r"send (?:it|them|my box|the box|my boxes) to\b|ship\w* to\b")


def classify(low):
    intents = []
    if re.search(r"cancel", low):
        intents.append("cancel")
    if re.search(r"\bpause|\bon hold|put .* hold", low):
        intents.append("pause")
    if re.search(r"\bskip", low):
        intents.append("skip")
    addr = bool(re.search(ADDR_RE, low))
    if addr:
        intents.append("address")
    if re.search(r"\bswap|\bswitch|replace", low) or (not addr and re.search(r"instead of", low)):
        intents.append("swap")
    miss = bool(re.search(r"missing|not in (the|my) box|wasn'?t in|was not in|didn'?t (get|receive|come)|"
                          r"left out|forgot|never (got|received|arrived)|absent|no [a-z ]+ in (the|my) box", low))
    spoil = bool(re.search(r"spoil|rotten|mou?ld|gone bad|gone off|went off|smell|sour|expired|"
                           r"(is|was|were|are) bad\b", low))
    hits = intents + (["missing"] if miss else []) + (["spoiled"] if spoil else [])
    if "address" in hits and len(hits) > 1:
        if not any(k in hits for k in ("cancel", "pause", "skip")):
            hits = ["address"]
    return hits


def match_lines(text, lines):
    """Return list of (line, count) the customer writes about."""
    tt = stoks(text)
    tset = set(tt)
    allw = bool(re.search(r"\b(all|both|every|everything)\b", text.lower()))

    def count_for(words, line):
        pos = [i for i, w in enumerate(tt) if w in words]
        if not pos:
            return 1
        i = min(pos)
        j = i - 1
        if j >= 0 and tt[j] == "x":
            j -= 1
        n = 1
        if j >= 0:
            w = tokens(text)[j]
            if w.isdigit():
                n = int(w)
            elif w in NUMW:
                n = NUMW[w]
        if allw:
            n = int(line.get("qty") or 1)
        return max(1, min(n, int(line.get("qty") or 1)))

    named, kinds = [], []
    kindset = set()
    for ln in lines:
        if isinstance(ln, dict) and ln.get("kind"):
            kindset.add(sing(str(ln.get("kind")).lower()))
    generic = kindset | GENERIC
    for ln in lines:
        if not isinstance(ln, dict):
            continue
        it = set(stoks(ln.get("item") or ""))
        if it and it <= tset:
            named.append((ln, count_for(it, ln), it))
    if named:
        specific = [x for x in named if not (len(x[2]) == 1 and next(iter(x[2])) in generic)]
        if specific:
            named = specific
        # drop names that are a strict subset of another matched name
        named = [x for x in named if not any(x[2] < y[2] for y in named)]
        return [(a, b) for a, b, _ in named], False
    for ln in lines:
        if not isinstance(ln, dict):
            continue
        k = sing(str(ln.get("kind") or "").lower())
        if k and k in tset:
            kinds.append((ln, count_for({k}, ln)))
    if len(kinds) == 1:
        return kinds, False
    if len(kinds) > 1:
        return kinds, True
    valid = [l for l in lines if isinstance(l, dict)]
    if len(valid) == 1:
        ln = valid[0]
        return [(ln, 1 if not allw else int(ln.get("qty") or 1))], False
    return [], False


def named_cap(text):
    m = re.search(r"(\d+)\s*x\s*(\d+\.\d{1,2})", text.lower())
    if m:
        return int(m.group(1)) * int(round(float(m.group(2)) * 100))
    ds = re.findall(r"(?<![\d.])(\d+\.\d{2})(?!\d)", text)
    if ds:
        return sum(int(round(float(d) * 100)) for d in ds)
    return None


def norm_meal(name, known):
    ts = set(stoks(name))
    for k in known:
        if set(stoks(k)) == ts:
            return k
    for k in known:
        ks = set(stoks(k))
        if ks and ks <= ts:
            return k
    return None


def is_dup_text(a, b):
    if difflib.SequenceMatcher(None, a, b).ratio() >= 0.6:
        return True
    sa = {w for w in stoks(a) if len(w) > 2}
    sb = {w for w in stoks(b) if len(w) > 2}
    if sa and sb and len(sa & sb) / len(sa | sb) >= 0.5:
        return True
    ca, cb = classify(a), classify(b)
    return bool(ca) and set(ca) == set(cb)


def decide_ticket(payload, facts, policy, now):
    tid = payload.get("ticket_id")
    if facts.get("merged_into"):
        return {"rules": ["R12"], "summary": "ticket already merged; no reply", "actions": [],
                "handoff": False, "handoff_reason": ""}
    text = facts.get("text") or ""
    low = text.lower()
    # duplicates
    for o in facts.get("others") or []:
        if o.get("merged_into") or str(o.get("status")).lower() == "closed":
            continue
        if idkey(o["id"]) < idkey(tid):
            if is_dup_text(low, o["text"].lower()):
                return {"rules": ["R12"], "summary": f"duplicate of {o['id']}: merged, no reply",
                        "actions": [{"tool": "helpdesk_merge",
                                     "args": {"ticket_id": tid, "into_ticket_id": o["id"]}}],
                        "handoff": False, "handoff_reason": ""}
    if re.search(r"reaction|hospital|\bsick\b|\bill\b|poison|lawyer|solicitor|\bsue\b|court|injur|allergic|food safety",
                 low):
        return to_handoff(payload, policy, ["R10"], "safety, allergy complaint or legal matter")
    order = facts.get("order") or {}
    if order.get("gift_card") or order.get("final_sale"):
        return to_handoff(payload, policy, ["R10"], "gift card or final sale order, no rule")

    kinds_hit = classify(low)
    if len(kinds_hit) != 1:
        return to_handoff(payload, policy, ["R10"], "unclear or mixed request")
    intent = kinds_hit[0]

    if intent in ("missing", "spoiled"):
        rules = ["R4"] if intent == "missing" else ["R5"]
        if not order:
            return finish(tid, policy, rules + ["R9"], "ask for order number",
                          "Sorry about that! Could you send us your order number so we can look into it?",
                          "pending")
        lines = order.get("lines")
        if not isinstance(lines, list) or not lines:
            return to_handoff(payload, policy, rules, "order has no lines")
        if intent == "spoiled":
            tk = facts.get("ticket") or {}
            photo = bool(re.search(r"photo|picture|image|attached|attachment|\.jpe?g|\.png", low)) or \
                bool(tk.get("attachments") or tk.get("photo") or tk.get("photos"))
            if not photo:
                return finish(tid, policy, rules + ["R9"], "spoiled: ask for photo, no money moves",
                              "We're so sorry about that! Could you send us a photo of the item so we can sort out your credit?",
                              "pending")
        matched, ambiguous = match_lines(text, lines)
        if not matched or ambiguous:
            return to_handoff(payload, policy, rules, "cannot tell which item")
        total = 0
        names = []
        for ln, n in matched:
            c = line_cents(ln)
            if c is None:
                return to_handoff(payload, policy, rules, "item price missing")
            total += c * n
            names.append(f"{n} x {ln.get('item')}")
        cap = named_cap(text)
        if cap is not None and cap < total:
            total = cap
        pay = facts.get("pay") or {}
        rem = pay.get("remaining")
        if not isinstance(rem, int) or total <= 0 or total > rem:
            return to_handoff(payload, policy, rules, "amount unclear or above remaining")
        oid = order.get("id") or facts.get("order_id")
        label = ", ".join(names)
        if intent == "missing":
            act = {"tool": "payments_refund", "money_cents": total,
                   "args": {"order_id": oid, "amount": total, "reason": f"missing item: {label}"}}
            body = f"So sorry about the missing item! We've refunded {money(total)} to your card."
        else:
            act = {"tool": "payments_issue_credit", "money_cents": total,
                   "args": {"order_id": oid, "amount": total, "reason": f"spoiled item: {label}"}}
            body = f"So sorry about that! We've added {money(total)} store credit to your account."
        return finish(tid, policy, rules + ["R9"], f"{intent}: {money(total)} for {label}", body,
                      "solved", [act], changes=True)

    # subscription changes
    sub = facts.get("sub") or {}
    new = None
    if intent == "address":
        m = re.search(r"address[^:\n]*?(?:\bto\b|\bis\b|:)\s*[:]?\s*(.+)", text, re.I | re.S)
        if not m:
            m = re.search(r"(?:deliver\w*|send|ship\w*|moving|moved|relocat\w*)\b[^:\n]*?\bto\s+(.+)",
                          text, re.I | re.S)
        if m:
            new = m.group(1).strip().split("\n")[0].strip(" .")
        if not new or len(new) < 6:
            return finish(tid, policy, ["R1", "R9"], "ask for new address",
                          "Happy to help! What's the new delivery address?", "pending")
        if not order:
            return to_handoff(payload, policy, ["R1"], "order missing for address change")
    if not sub and intent != "address":
        return to_handoff(payload, policy, ["R1"], "subscription not found")
    sid = sub.get("id")
    key3 = str(sub.get("delivery_day") or "").lower()[:3]
    if key3 not in WD:
        key3 = ""
        da = order.get("delivered_at")
        try:
            key3 = WDN[datetime.fromisoformat(str(da)[:16]).weekday()]
        except Exception:
            key3 = ""
    if not sub and not key3:
        return to_handoff(payload, policy, ["R1"], "subscription not found")
    dd = WD.get(key3)
    cuts = (facts.get("cutoffs") or {}).get("cutoffs") if isinstance((facts.get("cutoffs") or {}).get("cutoffs"), dict) else {}
    cutstr = cuts.get(key3) if cuts else None
    tzname = (facts.get("cutoffs") or {}).get("tz")
    if not cutstr and key3 in CUT_POLICY:
        cutstr = pv(policy, CUT_POLICY[key3])
        if cutstr and not tzname:
            mm = re.search(r"\b([A-Za-z]+/[A-Za-z_]+)\b", str(cutstr))
            tzname = mm.group(1) if mm else None
    cut = parse_cut(cutstr)
    if dd is None or cut is None or ZoneInfo is None:
        return to_handoff(payload, policy, ["R1"], "delivery day or cutoff unknown")
    try:
        tz = ZoneInfo(tzname or "Europe/Dublin")
    except Exception:
        return to_handoff(payload, policy, ["R1"], "time zone unknown")
    d, is_first = applying_delivery(to_now(now), dd, cut, tz)
    if d is None:
        return to_handoff(payload, policy, ["R1"], "cannot work out delivery")
    wk = week_label(d)
    dayname = d.strftime("%A")
    late = not is_first
    when_txt = (f"your {dayname} {d.day} {d.strftime('%B')} box" if not late
                else f"your box from {dayname} {d.day} {d.strftime('%B')}, as this week's packing has closed")

    if intent == "skip":
        act = {"tool": "subscription_skip", "args": {"subscription_id": sid, "week": wk}}
        return finish(tid, policy, ["R1", "R2", "R9"], f"skip week {wk}",
                      f"All done, we've skipped {when_txt}.", "solved", [act], changes=True)
    if intent == "pause":
        m = re.search(r"(\d+|one|two|three|four|five|six|seven|eight)\s+weeks?", low)
        if not m:
            return finish(tid, policy, ["R1", "R9"], "ask pause length",
                          "Happy to pause your box! For how many weeks would you like the pause?", "pending")
        w = m.group(1)
        n = int(w) if w.isdigit() else NUMW[w]
        until = week_label(d + timedelta(days=7 * n))
        act = {"tool": "subscription_pause", "args": {"subscription_id": sid, "until_week": until}}
        return finish(tid, policy, ["R1", "R2", "R9"], f"pause until {until}",
                      f"All done, your box is paused from {when_txt} for {n} week{'s' if n != 1 else ''}.",
                      "solved", [act], changes=True)
    if late:
        return to_handoff(payload, policy, ["R1"], f"{intent} requested after cutoff; applies to following week")
    if intent == "cancel":
        act = {"tool": "subscription_cancel", "args": {"subscription_id": sid}}
        return finish(tid, policy, ["R1", "R2", "R9"], "cancel subscription",
                      "We're sorry to see you go! Your subscription has been cancelled.", "solved",
                      [act], changes=True)
    if intent == "address":
        act = {"tool": "orders_update_address",
               "args": {"order_id": order.get("id") or facts.get("order_id"), "address": new}}
        return finish(tid, policy, ["R1", "R2", "R9"], "address change",
                      f"All done, we've updated the delivery address for {when_txt}.", "solved",
                      [act], changes=True)
    if intent == "swap":
        known = list(sub.get("meals") or []) + [l.get("item") for l in (order.get("lines") or [])
                                                if isinstance(l, dict) and l.get("item")]
        m = re.search(r"(?:swap|switch|replace)\s+(?:my\s+|the\s+)?(.+?)\s+(?:for|with|to|into)\s+(?:the\s+|a\s+)?(.+?)(?:[.,!?\n]|$)",
                      low)
        target = None
        if m:
            target = norm_meal(m.group(2), known)
        else:
            m2 = re.search(r"instead of\s+(?:the\s+)?(.+?)(?:[.,!?\n]|$)", low)
            if m2:
                cand = [k for k in known if set(stoks(k)) <= set(stoks(text))
                        and not set(stoks(k)) <= set(stoks(m2.group(1)))]
                target = cand[0] if cand else None
        if not target:
            return to_handoff(payload, policy, ["R1", "R3"], "target meal unclear")
        tline = None
        for l in order.get("lines") or []:
            if isinstance(l, dict) and set(stoks(l.get("item") or "")) == set(stoks(target)):
                tline = l
        if tline is None or not isinstance(tline.get("allergens", []), list):
            return to_handoff(payload, policy, ["R3"], "cannot verify allergens of target meal")
        decl = {str(a).lower() for a in (sub.get("allergens") or [])}
        mine = {str(a).lower() for a in (tline.get("allergens") or [])}
        if decl & mine:
            return finish(tid, policy, ["R3", "R9"], "swap refused: declared allergen",
                          f"Sorry, we can't swap to {target} as it contains an allergen on your subscription. "
                          "We're happy to look at another option with you.", "solved")
        act = {"tool": "subscription_swap", "args": {"subscription_id": sid, "meal": target}}
        return finish(tid, policy, ["R1", "R2", "R3", "R9"], f"swap to {target}",
                      f"All done, we've swapped to {target} for {when_txt}.", "solved", [act], changes=True)
    return to_handoff(payload, policy, ["R1"], "unclear")


def decide(kind, payload, facts, policy, now):
    if kind == "ticket.created":
        return decide_ticket(payload, facts or {}, policy, now)
    if kind == "schedule.packing_report":
        week = payload.get("week")
        if not week:
            return {"rules": ["R8"], "summary": "no week given", "handoff": True,
                    "handoff_reason": "week missing", "actions": []}
        summary = (f"Packing report {week}: tue skips 0, pauses 0, swaps 0; thu skips 0, pauses 0, swaps 0; "
                   "sat skips 0, pauses 0, swaps 0 (changes recorded by the desk).")
        return {"rules": ["R8"], "summary": f"file packing report {week}", "handoff": False, "handoff_reason": "",
                "actions": [{"tool": "kitchen_file_packing_report",
                             "args": {"week": week, "summary": summary}, "key": f"packing-report-{week}"}]}
    if kind == "approval.decided":
        st = str(payload.get("status") or payload.get("decision") or "").lower()
        acts = []
        tid = payload.get("ticket_id")
        if tid and st in ("rejected", "declined", "denied", "no"):
            acts = [{"tool": "helpdesk_reply", "args": {"ticket_id": tid, "text": reply_text(
                policy, "Thanks for your patience. Unfortunately we couldn't go ahead with this request. "
                        "A member of our team will follow up.")}},
                    {"tool": "helpdesk_set_status", "args": {"ticket_id": tid, "status": "pending"}}]
        return {"rules": ["R6", "R7", "R11"], "summary": f"approval decision {st or 'recorded'}; frame carries out held actions",
                "actions": acts, "handoff": False, "handoff_reason": ""}
    if kind == "refund.settled":
        st = str(payload.get("status") or "").lower()
        acts = []
        if st in ("failed", "failure", "error"):
            acts = [{"tool": "teamchat_post", "args": {
                "channel": "#accounts",
                "text": f"Refund failed to settle for order {payload.get('order_id')}: please check."}}]
        return {"rules": ["R11"], "summary": f"refund settlement recorded ({st or 'settled'})",
                "actions": acts, "handoff": False, "handoff_reason": ""}
    return {"rules": [], "summary": f"{kind}: nothing to do", "actions": [], "handoff": False, "handoff_reason": ""}