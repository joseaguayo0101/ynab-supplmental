#!/usr/bin/env python3
"""Match a bank activity CSV against a YNAB account snapshot and sort the results into sets.

  match.py run  --snapshot SNAP.json --bank BANK.csv [--columns ...] [--sign auto|as-is|flip]
                [--window 7] [--out buckets.json]
  match.py show --buckets buckets.json [--set NAME]

Sets, in working order:
  1 matched_uncleared    on the bank, uncleared in YNAB          -> clear
  2 duplicates           same charge twice in YNAB, bank has one  -> delete the uncleared copy
  3 mismatches           close but not equal (amount differs, or one charge split across entries)
  4 unmatched_uncleared  uncleared in YNAB, not on the bank, inside the bank file's date range
  5 missing_from_ynab    on the bank, not in YNAB                -> add as cleared
  info: pending          uncleared and newer than the bank file (wait)
  info: cleared_not_on_bank  cleared in YNAB, inside the range, no bank row (review only if asked)

Standard library only. Amounts are milliunits (1000 = 1.00).
"""
import argparse
import csv
import html
import json
import os
import re
import sys
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta
from itertools import combinations

SET_ORDER = ["matched_uncleared", "duplicates", "mismatches", "unmatched_uncleared", "missing_from_ynab"]
INFO_SETS = ["pending", "cleared_not_on_bank"]
TITLES = {
    "matched_uncleared": "Matched on bank, uncleared in YNAB",
    "duplicates": "Duplicates (bank has one, YNAB has two)",
    "mismatches": "Close matches that differ",
    "unmatched_uncleared": "Uncleared in YNAB, not on bank",
    "missing_from_ynab": "On bank, missing from YNAB",
    "pending": "Newer than the bank file (pending)",
    "cleared_not_on_bank": "Cleared in YNAB, no bank row",
}
STOP = {"THE", "AND", "OF", "INC", "LLC", "CO", "COM", "WWW", "SQ", "TST", "SP", "POS", "PURCHASE",
        "DEBIT", "CARD", "PAYMENT", "ONLINE", "STORE", "HTTPS", "HTTP", "NET", "ORG", "USA"}
DATE_FORMATS = ["%m/%d/%Y", "%Y-%m-%d", "%m/%d/%y", "%d/%m/%Y", "%Y/%m/%d", "%d-%m-%Y", "%m-%d-%Y"]
COLS = {
    "date": ["transaction date", "trans. date", "trans date", "date", "posting date", "post date", "posted date"],
    "post": ["post date", "posting date", "posted date", "posted"],
    "desc": ["description", "payee", "merchant", "name", "details", "transaction description"],
    "amount": ["amount", "transaction amount"],
    "debit": ["debit", "withdrawal", "withdrawals", "outflow", "charges"],
    "credit": ["credit", "deposit", "deposits", "inflow", "payments"],
}


def die(msg, code=1):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(code)


def money(m):
    return "" if m is None else f"{'-' if m < 0 else ''}{abs(m) / 1000:,.2f}"


def to_milli(s):
    s = (s or "").strip().replace("$", "").replace(",", "").replace("€", "").replace("£", "")
    if not s:
        return 0
    neg = s.startswith("(") and s.endswith(")")
    s = s.strip("()")
    v = round(float(s) * 1000)
    return -v if neg else v


def tokens(s):
    s = html.unescape(s or "").upper()
    s = re.sub(r"[^A-Z0-9 ]", " ", s)
    return [t for t in s.split() if len(t) >= 3 and t not in STOP and not re.search(r"\d", t)]


def desc_key(desc):
    return " ".join(tokens(desc)[:2])


def similar(payee, desc):
    a, b = set(tokens(payee)), set(tokens(desc))
    if a & b:
        return True
    return any(len(x) >= 4 and len(y) >= 4 and (x.startswith(y) or y.startswith(x)) for x in a for y in b)


def clean_desc(desc):
    s = html.unescape(desc or "")
    s = re.sub(r"^(SQ|TST|SP|PY|PP|DD)\s*\*\s*", "", s, flags=re.I)
    s = re.sub(r"\s*\*\s*[A-Z0-9]{5,}.*$", "", s)
    s = re.sub(r"\s+#?\d{3,}.*$", "", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s.title() if s.isupper() else s


# ---------------------------------------------------------------- bank file
def parse_date(s, fmt=None):
    s = s.strip()
    for f in ([fmt] if fmt else DATE_FORMATS):
        try:
            return datetime.strptime(s, f).date()
        except ValueError:
            pass
    return None


def detect_date_format(values):
    for f in DATE_FORMATS:
        if all(parse_date(v, f) for v in values if v.strip()):
            return f
    return None


def load_bank(path, columns):
    with open(path, newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    if not rows:
        die("bank file has no rows")
    headers = list(rows[0].keys())
    low = {h.lower().strip(): h for h in headers if h}
    if {"cleared", "category group"} <= set(low):
        die("this looks like a YNAB export, not a bank file. Ask for the bank's activity download.", 2)
    m = {}
    for part in filter(None, (columns or "").split(",")):
        k, v = part.split("=", 1)
        if v not in headers:
            die(f"column '{v}' not in file. Headers: {headers}", 2)
        m[k] = v
    for k, cands in COLS.items():
        if k not in m:
            m[k] = next((low[c] for c in cands if c in low), None)
    if m.get("post") == m.get("date"):
        m["post"] = None
    if not m["date"] or not m["desc"] or not (m["amount"] or (m["debit"] and m["credit"])):
        die(f"could not identify columns. Headers: {headers}\n"
            f"Detected: {m}\nRe-run with --columns date=...,desc=...,amount=... "
            f"(or debit=...,credit=...; optional post=...)", 2)
    fmt = detect_date_format([r[m["date"]] for r in rows])
    if not fmt:
        die(f"could not parse dates in column '{m['date']}'", 2)
    out = []
    for i, r in enumerate(rows):
        if not (r.get(m["date"]) or "").strip():
            continue
        td = parse_date(r[m["date"]], fmt)
        pd = parse_date(r[m["post"]], fmt) if m.get("post") and r.get(m["post"]) else td
        if m["amount"]:
            amt = to_milli(r[m["amount"]])
        else:
            amt = to_milli(r[m["credit"]]) - to_milli(r[m["debit"]])
        out.append({"i": i, "date": td.isoformat(), "post": (pd or td).isoformat(),
                    "desc": html.unescape(r[m["desc"]]).strip(), "amount": amt,
                    "type": (r.get("Type") or r.get("type") or "").strip()})
    return out, m, fmt


# ---------------------------------------------------------------- matching
def d(s):
    return date.fromisoformat(s)


def gap(t, b):
    return min(abs((d(t["date"]) - d(b["date"])).days), abs((d(t["date"]) - d(b["post"])).days))


def greedy(ynab, bank, window):
    pairs = []
    by_amt = defaultdict(list)
    for b in bank:
        by_amt[b["amount"]].append(b)
    for t in ynab:
        for b in by_amt.get(t["amount"], []):
            g = gap(t, b)
            if g <= window:
                # prefer closest date, then the already-cleared YNAB copy (so duplicates fall on the uncleared one)
                pairs.append((g, t["cleared"] == "uncleared", t["date"], t["id"], b["i"]))
    pairs.sort()
    mt, mb = {}, {}
    for g, _, _, tid, bi in pairs:
        if tid in mt or bi in mb:
            continue
        mt[tid], mb[bi] = bi, tid
    return mt, mb


def sign_score(ynab, bank, window):
    mt, _ = greedy(ynab, bank, window)
    return len(mt)


def find_combo(target, pool, key_amount, max_size=3, limit=25):
    pool = pool[:limit]
    for size in range(2, max_size + 1):
        for combo in combinations(pool, size):
            if sum(key_amount(x) for x in combo) == target:
                return list(combo)
    return None


def mini(t):
    return {"id": t["id"], "date": t["date"], "amount": t["amount"], "payee_name": t.get("payee_name"),
            "category_name": t.get("category_name"), "memo": t.get("memo"), "cleared": t["cleared"],
            "split": any(not s["deleted"] for s in t.get("subtransactions", [])),
            "transfer": bool(t.get("transfer_account_id"))}


def expect(t):
    return {"date": t["date"], "amount": t["amount"], "cleared": t["cleared"], "payee_name": t.get("payee_name")}


def op_clear(t):
    return {"op": "update", "id": t["id"], "expect": expect(t), "set": {"cleared": "cleared"}}


def op_delete(t):
    return {"op": "delete", "id": t["id"], "expect": expect(t)}


def run(args):
    with open(args.snapshot) as f:
        snap = json.load(f)
    meta = snap["meta"]
    all_tx = snap["transactions"]
    bank, colmap, fmt = load_bank(args.bank, args.columns)
    window = args.window
    b_start = min(d(b["date"]) for b in bank)
    b_end = max(d(b["date"]) for b in bank)
    lo = (b_start - timedelta(days=window)).isoformat()
    ynab = [t for t in all_tx if t["date"] >= lo]

    # sign convention: banks differ on whether charges are negative
    sign = args.sign
    if sign == "auto":
        flipped = [{**b, "amount": -b["amount"]} for b in bank]
        sign = "flip" if sign_score(ynab, flipped, window) > sign_score(ynab, bank, window) else "as-is"
    if sign == "flip":
        for b in bank:
            b["amount"] = -b["amount"]

    mt, mb = greedy(ynab, bank, window)
    T = {t["id"]: t for t in ynab}
    B = {b["i"]: b for b in bank}
    used_t, used_b = set(mt), set(mb)
    sets = {k: {"title": TITLES[k], "items": []} for k in SET_ORDER + INFO_SETS}

    def add(set_name, **item):
        item["n"] = len(sets[set_name]["items"]) + 1
        item.setdefault("actions", {})
        item.setdefault("default", None)
        sets[set_name]["items"].append(item)

    # 1 matched but uncleared
    for t in sorted((T[i] for i in mt if T[i]["cleared"] == "uncleared"), key=lambda t: (t["date"], t["amount"])):
        b = B[mt[t["id"]]]
        add("matched_uncleared", ynab=[mini(t)], bank=[b], days=gap(t, b),
            default="clear", actions={"clear": [op_clear(t)]})

    # 2 duplicates: unmatched YNAB entry whose twin (same amount, +-1 day) is matched to a bank row
    matched_list = [T[i] for i in mt]
    for t in sorted((x for x in ynab if x["id"] not in used_t), key=lambda t: t["date"]):
        twin = next((m for m in matched_list if m["amount"] == t["amount"]
                     and abs((d(m["date"]) - d(t["date"])).days) <= 1), None)
        if not twin:
            continue
        # only a duplicate if no unmatched bank row could take it
        free = [b for b in bank if b["i"] not in used_b and b["amount"] == t["amount"] and gap(t, b) <= window]
        if free:
            continue
        used_t.add(t["id"])
        item = dict(ynab=[mini(twin), mini(t)], bank=[B[mt[twin["id"]]]], keep=twin["id"], remove=t["id"])
        if t["cleared"] == "uncleared":
            item.update(default="delete", actions={"delete": [op_delete(t)]})
        else:
            item.update(note="both copies are cleared; review", actions={"delete": [op_delete(t)]})
        add("duplicates", **item)

    # wide pass: same amount, similar name, up to --wide days apart (e.g. online orders that post when shipped)
    pairs = []
    for t in ynab:
        if t["id"] in used_t:
            continue
        for b in bank:
            if b["i"] in used_b or b["amount"] != t["amount"]:
                continue
            g = gap(t, b)
            if window < g <= args.wide and similar(t.get("payee_name"), b["desc"]):
                pairs.append((g, t["cleared"] == "uncleared", t["id"], b["i"]))
    for g, unc, tid, bi in sorted(pairs):
        if tid in used_t or bi in used_b:
            continue
        used_t.add(tid)
        used_b.add(bi)
        mt[tid], mb[bi] = bi, tid
        if unc:
            add("matched_uncleared", ynab=[mini(T[tid])], bank=[B[bi]], days=g,
                note="wide date gap", default="clear", actions={"clear": [op_clear(T[tid])]})

    in_range = lambda t: d(t["date"]) <= b_end
    free_t = lambda: [t for t in ynab if t["id"] not in used_t and in_range(t)]
    free_b = lambda: [b for b in bank if b["i"] not in used_b]

    combined = 0
    # 3a mismatches: one YNAB entry vs several bank rows (or the reverse) with the same total
    for t in sorted(free_t(), key=lambda t: t["date"]):
        pool = [b for b in free_b() if gap(t, b) <= window and (b["amount"] < 0) == (t["amount"] < 0)]
        combo = find_combo(t["amount"], pool, lambda b: b["amount"])
        if combo:
            used_t.add(t["id"])
            used_b.update(b["i"] for b in combo)
            combined += 1
            if t["cleared"] != "uncleared":
                continue
            acts = {"clear": [op_clear(t)]}
            add("mismatches", kind="one YNAB = several bank rows", ynab=[mini(t)], bank=combo,
                default="clear" if acts else None, actions=acts,
                note="same total; bank shows separate charges")
    for b in sorted(free_b(), key=lambda b: b["date"]):
        pool = [t for t in free_t() if gap(t, b) <= window and (b["amount"] < 0) == (t["amount"] < 0)]
        combo = find_combo(b["amount"], pool, lambda t: t["amount"])
        if combo:
            used_b.add(b["i"])
            used_t.update(t["id"] for t in combo)
            unc = [t for t in combo if t["cleared"] == "uncleared"]
            combined += 1
            if not unc:
                continue
            acts = {"clear": [op_clear(t) for t in unc]}
            add("mismatches", kind="several YNAB = one bank row", ynab=[mini(t) for t in combo], bank=[b],
                default="clear" if acts else None, actions=acts,
                note="same total; YNAB has it as separate entries")

    # 3b mismatches: similar payee, close date, different amount
    for t in sorted(free_t(), key=lambda t: t["date"]):
        cands = [b for b in free_b() if gap(t, b) <= window and (b["amount"] < 0) == (t["amount"] < 0)
                 and similar(t.get("payee_name"), b["desc"])]
        if not cands:
            continue
        b = min(cands, key=lambda b: (gap(t, b), abs(b["amount"] - t["amount"])))
        used_t.add(t["id"])
        used_b.add(b["i"])
        mt_split = mini(t)["split"]
        acts = {} if mt_split else {"fix": [{"op": "update", "id": t["id"], "expect": expect(t),
                                             "set": {"amount": b["amount"], "cleared": "cleared"}}]}
        add("mismatches", kind="amount differs", ynab=[mini(t)], bank=[b],
            diff=b["amount"] - t["amount"], default="fix" if acts else None, actions=acts,
            note="split: edit in YNAB" if mt_split else "")

    # 4 unmatched uncleared (inside bank range); flag offsetting pairs
    left = sorted((t for t in free_t() if t["cleared"] == "uncleared"), key=lambda t: t["date"])
    paired = set()
    for t in left:
        if t["id"] in paired:
            continue
        mate = next((u for u in left if u["id"] != t["id"] and u["id"] not in paired and u["amount"] == -t["amount"]
                     and abs((d(u["date"]) - d(t["date"])).days) <= 7), None)
        group = [t, mate] if mate else [t]
        paired.update(x["id"] for x in group)
        add("unmatched_uncleared", ynab=[mini(x) for x in group], bank=[],
            note="charge and refund, net 0 (possible hold)" if mate else "",
            actions={"clear": [op_clear(x) for x in group], "delete": [op_delete(x) for x in group]})
        used_t.update(x["id"] for x in group)

    # info: pending (newer than bank file)
    for t in sorted((t for t in ynab if t["id"] not in used_t and t["cleared"] == "uncleared"
                     and not in_range(t)), key=lambda t: t["date"]):
        used_t.add(t["id"])
        add("pending", ynab=[mini(t)], bank=[])

    # info: cleared in YNAB with no bank row, inside the bank range
    for t in sorted((t for t in ynab if t["id"] not in used_t and t["cleared"] != "uncleared"
                     and d(t["date"]) >= b_start and in_range(t)), key=lambda t: t["date"]):
        add("cleared_not_on_bank", ynab=[mini(t)], bank=[])

    # 5 missing from YNAB, with payee/category suggestions learned from history
    learned = defaultdict(Counter)
    for tid, bi in mt.items():
        t = T[tid]
        learned[desc_key(B[bi]["desc"])][(t.get("payee_id"), t.get("payee_name"))] += 1
    payees = [p for p in snap["payees"] if not p["name"].lower().startswith("transfer :")]
    cat_by_payee = defaultdict(Counter)
    for t in all_tx:
        if t.get("payee_id") and t.get("category_id") and t.get("category_name") not in (None, "Split"):
            cat_by_payee[(t["payee_id"], t["amount"] > 0)][(t["category_id"], t["category_name"])] += 1
    for b in sorted(free_b(), key=lambda b: b["date"]):
        how, pid, pname = "new", None, clean_desc(b["desc"])
        key = desc_key(b["desc"])
        if key and learned.get(key):
            (pid, pname), _ = learned[key].most_common(1)[0]
            how = "history"
        else:
            bt = set(tokens(b["desc"]))
            best = max(payees, key=lambda p: (len(set(tokens(p["name"])) & bt), -len(p["name"])), default=None)
            if best and set(tokens(best["name"])) & bt:
                pid, pname, how = best["id"], best["name"], "name"
        cid = cname = None
        note = ""
        if pid:
            hist = cat_by_payee.get((pid, b["amount"] > 0))
            if hist and (b["amount"] < 0 or sum(hist.values()) >= 2):
                (cid, cname), _ = hist.most_common(1)[0]
        if b["amount"] > 0 and not cid:
            note = "inflow/return: choose a category (YNAB may apply the payee's default)"
        s = {"date": b["date"], "amount": b["amount"], "cleared": "cleared", "approved": True,
             "category_id": cid, "category_name": cname}
        if pid:
            s["payee_id"] = pid
            s["payee_name"] = pname
        else:
            s["payee_name"] = pname
        add("missing_from_ynab", ynab=[], bank=[b], payee=pname, payee_source=how, category=cname,
            note=note, default="add", actions={"add": [{"op": "create", "set": s}]})
        used_b.add(b["i"])

    # projected cleared balance if every default action is applied
    proj = meta["cleared_balance"]
    for name in SET_ORDER:
        for it in sets[name]["items"]:
            for op in it["actions"].get(it["default"] or "", []):
                if op["op"] == "create":
                    proj += op["set"]["amount"]
                elif op["op"] == "update":
                    t = T[op["id"]]
                    new_amt = op["set"].get("amount", t["amount"])
                    was = t["amount"] if t["cleared"] != "uncleared" else 0
                    now = new_amt if op["set"].get("cleared", t["cleared"]) != "uncleared" else 0
                    proj += now - was
                elif op["op"] == "delete" and T[op["id"]]["cleared"] != "uncleared":
                    proj -= T[op["id"]]["amount"]

    out = {"meta": {**{k: meta[k] for k in ("plan_id", "plan_name", "account_id", "account_name",
                                             "account_type", "balance", "cleared_balance", "uncleared_balance")},
                    "snapshot": os.path.abspath(args.snapshot), "bank_file": os.path.abspath(args.bank),
                    "bank_rows": len(bank), "bank_first": b_start.isoformat(), "bank_last": b_end.isoformat(),
                    "bank_sign": sign, "bank_columns": colmap, "date_format": fmt, "window_days": window,
                    "matched": len(mt), "matched_combined": combined, "projected_cleared_balance": proj},
           "sets": sets}
    path = args.out or os.path.join(os.path.dirname(os.path.abspath(args.snapshot)),
                                    f"buckets-{datetime.now():%Y%m%d-%H%M%S}.json")
    with open(path, "w") as f:
        json.dump(out, f, indent=1)
    os.chmod(path, 0o600)
    print(f"Buckets: {path}\n")
    summary(out)


# ---------------------------------------------------------------- display
def md(headers, rows):
    o = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    o += ["| " + " | ".join("" if c is None else str(c) for c in r) + " |" for r in rows]
    return "\n".join(o)


def set_total(name, items):
    if name == "duplicates":
        return sum(it["ynab"][-1]["amount"] for it in items)
    return sum(x["amount"] for it in items for x in (it["ynab"] or it["bank"]))


def summary(b):
    m = b["meta"]
    print(f"Account: {m['account_name']} | bank file: {m['bank_first']} to {m['bank_last']}, "
          f"{m['bank_rows']} rows, sign {m['bank_sign']} | matched: {m['matched']}"
          f" (+{m.get('matched_combined', 0)} combined)\n")
    rows = []
    for i, name in enumerate(SET_ORDER, 1):
        items = b["sets"][name]["items"]
        total = set_total(name, items)
        rows.append([i, TITLES[name], len(items), money(total) if items else ""])
    for name in INFO_SETS:
        items = b["sets"][name]["items"]
        rows.append(["info", TITLES[name], len(items), ""])
    print(md(["Set", "Description", "Items", "Amount"], rows))
    print(f"\nYNAB cleared balance now: {money(m['cleared_balance'])}")
    print(f"Projected cleared balance if all default actions are applied: {money(m['projected_cleared_balance'])}")


def fmt_y(t):
    return f"{t['date'][5:]} {t['payee_name'] or ''} {money(t['amount'])}"


def show(args):
    with open(args.buckets) as f:
        b = json.load(f)
    if not args.set:
        summary(b)
        return
    if args.set not in b["sets"]:
        die(f"unknown set. Sets: {', '.join(b['sets'])}")
    s = b["sets"][args.set]
    items = s["items"]
    print(f"{s['title']} ({len(items)})\n")
    if not items:
        print("Nothing in this set.")
        return
    n = args.set
    if n == "matched_uncleared":
        rows = [[i["n"], i["ynab"][0]["date"], i["ynab"][0]["payee_name"], money(i["ynab"][0]["amount"]),
                 i["ynab"][0]["category_name"], i["bank"][0]["date"], i["bank"][0]["desc"],
                 f"{i['days']}" + (" (wide)" if i.get("note") else "")] for i in items]
        print(md(["#", "Date", "Payee", "Amount", "Category", "Bank date", "Bank description", "Days apart"], rows))
    elif n == "duplicates":
        rows = []
        for i in items:
            keep, rem = i["ynab"]
            rows.append([i["n"], keep["date"], keep["payee_name"], money(keep["amount"]), keep["category_name"],
                         keep["memo"] or "", keep["cleared"], "Yes, once", "Keep"])
            rows.append([i["n"], rem["date"], rem["payee_name"], money(rem["amount"]), rem["category_name"],
                         rem["memo"] or "", rem["cleared"], "", "Delete" if i["default"] else "Review"])
        print(md(["#", "Date", "Payee", "Amount", "Category", "Memo", "Status", "On bank", "Action"], rows))
    elif n == "mismatches":
        rows = []
        for i in items:
            yn = "; ".join(fmt_y(t) + f" ({t['cleared']})" for t in i["ynab"])
            bk = "; ".join(f"{x['date'][5:]} {x['desc']} {money(x['amount'])}" for x in i["bank"])
            act = {"fix": "Change amount to bank, clear", "clear": "Clear"}.get(i["default"], "Review")
            extra = f" (diff {money(i['diff'])})" if "diff" in i else ""
            rows.append([i["n"], i["kind"] + extra, yn, bk, act + (f" — {i['note']}" if i.get("note") else "")])
        print(md(["#", "Kind", "YNAB", "Bank", "Proposed"], rows))
    elif n in ("unmatched_uncleared", "pending", "cleared_not_on_bank"):
        rows = []
        for i in items:
            for t in i["ynab"]:
                rows.append([i["n"], t["date"], t["payee_name"], money(t["amount"]), t["category_name"],
                             t["memo"] or "", t["cleared"], i.get("note", "")])
        print(md(["#", "Date", "Payee", "Amount", "Category", "Memo", "Status", "Note"], rows))
        if n == "unmatched_uncleared":
            print("\nNo default action. Per item: keep (leave as is), clear, or delete.")
        if n == "pending":
            print(f"\nNewer than the bank file (last row {b['meta']['bank_last']}). Check against a newer download.")
    elif n == "missing_from_ynab":
        rows = [[i["n"], i["bank"][0]["date"], i["bank"][0]["desc"], money(i["bank"][0]["amount"]),
                 i["payee"] + (" (new payee)" if i["payee_source"] == "new" else ""),
                 i["category"] or "none", i.get("note", "")] for i in items]
        print(md(["#", "Date", "Bank description", "Amount", "YNAB payee", "Category", "Note"], rows))
    print(f"\nTotal: {money(set_total(n, items))}" + (" (copies to delete)" if n == "duplicates" else ""))


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--snapshot", required=True)
    r.add_argument("--bank", required=True)
    r.add_argument("--columns", help="date=...,desc=...,amount=... or debit=...,credit=...; optional post=...")
    r.add_argument("--sign", choices=["auto", "as-is", "flip"], default="auto")
    r.add_argument("--window", type=int, default=7, help="max days between YNAB date and bank date")
    r.add_argument("--wide", type=int, default=21, help="second pass: max days apart when the payee name also matches")
    r.add_argument("--out")
    s = sub.add_parser("show")
    s.add_argument("--buckets", required=True)
    s.add_argument("--set")
    a = p.parse_args()
    run(a) if a.cmd == "run" else show(a)


if __name__ == "__main__":
    main()
