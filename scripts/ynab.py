#!/usr/bin/env python3
"""YNAB API helper for the ynab-reconcile skill.

Standard library only. The access token is never printed or written anywhere.

Commands
  config     show or save non-secret defaults (token source, plan, account)
  check      verify the token works and list plans
  accounts   list accounts in a plan
  snapshot   save the full account history (+ payees, categories) to JSON
  diff       compare two snapshots (added / removed / changed)
  balance    show balances; optionally compare with the bank's balance
  checklist  print a manual checklist for a set (user does the work)
  apply      dry-run or execute a set's actions (agent does the work)
  verify     check that a set's actions are reflected in YNAB (after the user did it)
  reconcile  mark all cleared transactions as reconciled

Amounts are YNAB milliunits internally (1000 = 1.00).
"""
import argparse
import json
import os
import ssl
import stat
import subprocess
import sys
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime

BASE = "https://api.ynab.com/v1"
CONFIG = os.path.expanduser("~/.config/ynab-reconcile/config.json")
WORK = os.path.expanduser("~/.cache/ynab-reconcile")
FULL_HISTORY = "1970-01-01"  # the API returns only ~1 year unless since_date is given
LIABILITY = {"creditCard", "lineOfCredit", "mortgage", "autoLoan", "studentLoan",
             "personalLoan", "medicalDebt", "otherDebt", "otherLiability"}
REQUESTS = 0


# ---------------------------------------------------------------- helpers
def die(msg, code=1):
    print(f"ERROR: {msg}", file=sys.stderr)
    sys.exit(code)


def money(milli):
    if milli is None:
        return ""
    sign = "-" if milli < 0 else ""
    return f"{sign}{abs(milli) / 1000:,.2f}"


def load_config():
    if os.path.exists(CONFIG):
        with open(CONFIG) as f:
            return json.load(f)
    return {}


def private_dir(path):
    os.makedirs(path, exist_ok=True)
    os.chmod(path, 0o700)
    return path


def get_token(args):
    cfg = load_config()
    tfile = getattr(args, "token_file", None) or os.environ.get("YNAB_TOKEN_FILE") or cfg.get("token_file")
    kc = getattr(args, "keychain", None) or os.environ.get("YNAB_KEYCHAIN_SERVICE") or cfg.get("keychain_service")
    if tfile:
        p = os.path.expanduser(tfile)
        if not os.path.exists(p):
            die(f"token file not found: {p}")
        mode = os.stat(p).st_mode
        if mode & (stat.S_IRGRP | stat.S_IROTH):
            print(f"WARNING: token file is readable by other users. Fix: chmod 600 {p}", file=sys.stderr)
        with open(p) as f:
            tok = "".join(f.read().split())
    elif kc:
        r = subprocess.run(["security", "find-generic-password", "-s", kc, "-w"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            die(f"keychain item '{kc}' not found")
        tok = r.stdout.strip()
    elif os.environ.get("YNAB_TOKEN"):
        tok = os.environ["YNAB_TOKEN"].strip()
    else:
        die("no token source. Use --token-file, --keychain, YNAB_TOKEN, or `config --set token_file=...`", 3)
    if not tok:
        die("token is empty")
    return tok


def ssl_context():
    """Verified TLS context. Adds system CA bundles for Python builds that ship without them."""
    ctx = ssl.create_default_context()
    try:
        import certifi  # optional
        ctx.load_verify_locations(certifi.where())
    except Exception:
        pass
    for path in ("/etc/ssl/cert.pem", "/etc/ssl/certs/ca-certificates.crt", "/etc/pki/tls/certs/ca-bundle.crt"):
        if os.path.exists(path):
            try:
                ctx.load_verify_locations(path)
            except Exception:
                pass
    return ctx


SSL_CTX = None


def api(args, method, path, body=None):
    global SSL_CTX
    SSL_CTX = SSL_CTX or ssl_context()
    global REQUESTS
    REQUESTS += 1
    req = urllib.request.Request(BASE + path, method=method)
    req.add_header("Authorization", "Bearer " + get_token(args))
    data = None
    if body is not None:
        data = json.dumps(body).encode()
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, data=data, timeout=60, context=SSL_CTX) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        try:
            err = json.load(e).get("error", {})
        except Exception:
            err = {}
        if e.code == 429:
            die("rate limited (200 requests/hour per token). Wait and retry.")
        if e.code == 401:
            die("token rejected (401). It may be revoked or mistyped.")
        die(f"HTTP {e.code} {err.get('name', '')}: {err.get('detail', '')} [{method} {path.split('?')[0]}]")
    except urllib.error.URLError as e:
        die(f"network error: {e.reason}")


def pick(items, wanted, kind):
    """Resolve by id, exact name (case-insensitive), or unique substring."""
    if not wanted:
        names = "\n  ".join(i["name"] for i in items)
        die(f"{kind} not specified. Options:\n  {names}", 2)
    for i in items:
        if i["id"] == wanted or i["name"].lower() == wanted.lower():
            return i
    hits = [i for i in items if wanted.lower() in i["name"].lower()]
    if len(hits) == 1:
        return hits[0]
    names = "\n  ".join(i["name"] for i in (hits or items))
    die(f"{kind} '{wanted}' is {'ambiguous' if hits else 'not found'}. Options:\n  {names}", 2)


def resolve(args, need_account=True):
    cfg = load_config()
    plans = api(args, "GET", "/plans")["data"]["plans"]
    plan = pick(plans, getattr(args, "plan", None) or cfg.get("plan"), "plan")
    if not need_account:
        return plan, None
    accts = [a for a in api(args, "GET", f"/plans/{plan['id']}/accounts")["data"]["accounts"] if not a["deleted"]]
    acct = pick(accts, getattr(args, "account", None) or cfg.get("account"), "account")
    return plan, acct


def fetch_txns(args, plan_id, account_id):
    d = api(args, "GET", f"/plans/{plan_id}/accounts/{account_id}/transactions?since_date={FULL_HISTORY}")
    return [t for t in d["data"]["transactions"] if not t["deleted"]]


def fetch_account(args, plan_id, account_id):
    return api(args, "GET", f"/plans/{plan_id}/accounts/{account_id}")["data"]["account"]


def short(t):
    return f"{t['date']} · {t.get('payee_name') or ''} · {money(t['amount'])}"


def md_table(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    for r in rows:
        out.append("| " + " | ".join("" if c is None else str(c) for c in r) + " |")
    return "\n".join(out)


def balances_table(before, after=None):
    rows = []
    for k, label in [("balance", "Balance"), ("cleared_balance", "Cleared"), ("uncleared_balance", "Uncleared")]:
        rows.append([label, money(before[k])] + ([money(after[k])] if after else []))
    return md_table(["", "Before", "After"] if after else ["", "Now"], rows)


# ---------------------------------------------------------------- set/action handling
def load_set(path, set_name):
    with open(path) as f:
        b = json.load(f)
    if set_name not in b["sets"]:
        die(f"set '{set_name}' not in {path}. Sets: {', '.join(b['sets'])}")
    return b, b["sets"][set_name]


def chosen_ops(items, select, choose):
    """Return [(item, action_name, [ops])] for selected items.

    select: '1,2,5' or 'all'. choose: '3=delete,4=clear' overrides the default action.
    """
    overrides = {}
    for part in filter(None, (choose or "").split(",")):
        n, a = part.split("=")
        overrides[int(n)] = a.strip()
    if select in (None, "all"):
        wanted = [] if overrides and select is None else [i["n"] for i in items]
    else:
        wanted = [int(x) for x in select.split(",") if x.strip()]
    wanted += [n for n in overrides if n not in wanted]
    out = []
    for n in wanted:
        item = next((i for i in items if i["n"] == n), None)
        if not item:
            die(f"item #{n} not in this set")
        action = overrides.get(n) or item.get("default")
        if not action:
            die(f"item #{n} has no default action; use --choose {n}=<{'|'.join(item['actions'])}>")
        if action not in item["actions"]:
            die(f"item #{n}: action '{action}' not available ({'|'.join(item['actions'])})")
        out.append((item, action, item["actions"][action]))
    return out


def describe(op):
    if op["op"] == "create":
        s = op["set"]
        return f"ADD {s['date']} · {s.get('payee_name') or ''} · {money(s['amount'])} · category: {s.get('category_name') or 'none'} · cleared"
    exp = op.get("expect", {})
    base = f"{exp.get('date')} · {exp.get('payee_name') or ''} · {money(exp.get('amount'))}"
    if op["op"] == "delete":
        return f"DELETE {base} ({exp.get('cleared')})"
    changes = ", ".join(
        f"{k}: {money(exp.get(k)) if k == 'amount' else exp.get(k)} -> {money(v) if k == 'amount' else v}"
        for k, v in op["set"].items())
    return f"UPDATE {base} -> {changes}"


# ---------------------------------------------------------------- commands
def cmd_config(args):
    cfg = load_config()
    if args.set:
        for kv in args.set:
            k, v = kv.split("=", 1)
            if k not in ("token_file", "keychain_service", "plan", "account"):
                die(f"unknown key {k}")
            if "token" in k.lower() and k != "token_file" and k != "keychain_service":
                die("never store the token itself")
            cfg[k] = v
        private_dir(os.path.dirname(CONFIG))
        with open(CONFIG, "w") as f:
            json.dump(cfg, f, indent=2)
        os.chmod(CONFIG, 0o600)
    print(json.dumps(cfg, indent=2) if cfg else "(no saved config)")


def cmd_check(args):
    api(args, "GET", "/user")
    plans = api(args, "GET", "/plans")["data"]["plans"]
    print("Token OK.\n")
    print(md_table(["Plan", "Last modified"], [[p["name"], p["last_modified_on"][:10]] for p in plans]))


def cmd_accounts(args):
    plan, _ = resolve(args, need_account=False)
    accts = [a for a in api(args, "GET", f"/plans/{plan['id']}/accounts")["data"]["accounts"] if not a["deleted"]]
    rows = [[a["name"], a["type"], money(a["balance"]), money(a["cleared_balance"]), "closed" if a["closed"] else ""]
            for a in accts]
    print(md_table(["Account", "Type", "Balance", "Cleared", ""], rows))


def take_snapshot(args, plan, acct, out=None):
    txns = fetch_txns(args, plan["id"], acct["id"])
    acct = fetch_account(args, plan["id"], acct["id"])
    payees = [{"id": p["id"], "name": p["name"]}
              for p in api(args, "GET", f"/plans/{plan['id']}/payees")["data"]["payees"] if not p["deleted"]]
    cats = []
    for g in api(args, "GET", f"/plans/{plan['id']}/categories")["data"]["category_groups"]:
        for c in g["categories"]:
            if not c["deleted"]:
                cats.append({"id": c["id"], "name": c["name"], "group": g["name"], "hidden": c["hidden"]})
    snap = {
        "meta": {"plan_id": plan["id"], "plan_name": plan["name"], "account_id": acct["id"],
                 "account_name": acct["name"], "account_type": acct["type"],
                 "taken_at": datetime.now().isoformat(timespec="seconds"),
                 "balance": acct["balance"], "cleared_balance": acct["cleared_balance"],
                 "uncleared_balance": acct["uncleared_balance"],
                 "last_reconciled_at": acct.get("last_reconciled_at")},
        "transactions": txns, "payees": payees, "categories": cats}
    if not out:
        d = private_dir(os.path.join(WORK, acct["id"][:8]))
        out = os.path.join(d, f"snapshot-{datetime.now():%Y%m%d-%H%M%S}.json")
    with open(out, "w") as f:
        json.dump(snap, f)
    os.chmod(out, 0o600)
    return snap, out


def cmd_snapshot(args):
    plan, acct = resolve(args)
    snap, out = take_snapshot(args, plan, acct, args.out)
    m = snap["meta"]
    tx = snap["transactions"]
    status = Counter(t["cleared"] for t in tx)
    print(f"Snapshot: {out}")
    print(f"Account: {m['account_name']} ({m['account_type']}) | transactions: {len(tx)} "
          f"| first: {min((t['date'] for t in tx), default='-')} | last reconciled: {m['last_reconciled_at']}")
    print(f"Status: {dict(status)}\n")
    print(balances_table(m))
    total = sum(t["amount"] for t in tx)
    if total != m["balance"]:
        print(f"\nWARNING: transactions sum to {money(total)} but balance is {money(m['balance'])}.")


def cmd_diff(args):
    with open(args.old) as f:
        old = json.load(f)
    with open(args.new) as f:
        new = json.load(f)
    o = {t["id"]: t for t in old["transactions"]}
    n = {t["id"]: t for t in new["transactions"]}
    fields = ["date", "amount", "payee_name", "category_name", "memo", "cleared", "approved", "flag_color"]
    rows = []
    for i in sorted(n.keys() - o.keys(), key=lambda i: n[i]["date"]):
        t = n[i]
        rows.append(["Added", t["date"], t["payee_name"], money(t["amount"]), t["category_name"], t["cleared"]])
    for i in sorted(o.keys() - n.keys(), key=lambda i: o[i]["date"]):
        t = o[i]
        rows.append(["Deleted", t["date"], t["payee_name"], money(t["amount"]), t["category_name"], t["cleared"]])
    for i in sorted(o.keys() & n.keys(), key=lambda i: n[i]["date"]):
        a, b = o[i], n[i]
        ch = []
        for k in fields:
            if a.get(k) != b.get(k):
                av, bv = (money(a[k]), money(b[k])) if k == "amount" else (a.get(k), b.get(k))
                ch.append(f"{k}: {av} -> {bv}")
        sa = [(s["amount"], s.get("category_id")) for s in a.get("subtransactions", []) if not s["deleted"]]
        sb = [(s["amount"], s.get("category_id")) for s in b.get("subtransactions", []) if not s["deleted"]]
        if sa != sb:
            ch.append("split lines changed")
        if ch:
            rows.append(["Changed", a["date"], a["payee_name"], money(a["amount"]), a["category_name"], "; ".join(ch)])
    if rows:
        print(md_table(["Change", "Date", "Payee", "Amount", "Category", "Detail"], rows))
    else:
        print("No changes.")
    print()
    print(balances_table(old["meta"], new["meta"]))


def cmd_balance(args):
    plan, acct = resolve(args)
    a = fetch_account(args, plan["id"], acct["id"])
    print(balances_table(a))
    if args.bank_balance is not None:
        bank = round(float(str(args.bank_balance).replace(",", "").replace("$", "")) * 1000)
        if a["type"] in LIABILITY and bank > 0:
            bank = -bank  # banks show amount owed as positive; YNAB stores it as negative
        gap = a["cleared_balance"] - bank
        print()
        print(md_table(["", "Amount"], [["Bank (YNAB sign)", money(bank)],
                                        ["YNAB cleared", money(a["cleared_balance"])],
                                        ["Difference", money(gap)]]))
        print("\nMATCH" if gap == 0 else "\nNO MATCH")


def cmd_checklist(args):
    b, s = load_set(args.buckets, args.set)
    picks = chosen_ops(s["items"], args.select, args.choose)
    print(f"In YNAB -> {b['meta']['account_name']}:")
    for item, action, ops in picks:
        for op in ops:
            print(f"[ ] #{item['n']} {describe(op)}")
    print('\nReply "done" when finished.')


def precheck(op, current):
    if op["op"] == "create":
        s = op["set"]
        dup = [t for t in current.values() if t["date"] == s["date"] and t["amount"] == s["amount"]]
        return ("already exists: " + short(dup[0])) if dup else None
    t = current.get(op["id"])
    if not t:
        return "no longer exists"
    for k, v in op.get("expect", {}).items():
        if k in ("date", "amount", "cleared") and t.get(k) != v:
            return f"changed since snapshot ({k}: {t.get(k)})"
    if op["op"] == "delete" and t.get("transfer_account_id"):
        return "is a transfer; deleting removes both sides"
    if op["op"] == "update" and "amount" in op["set"] and any(not x["deleted"] for x in t["subtransactions"]):
        return "split transaction amounts cannot be changed via the API"
    return None


def cmd_apply(args):
    b, s = load_set(args.buckets, args.set)
    pid, aid = b["meta"]["plan_id"], b["meta"]["account_id"]
    picks = chosen_ops(s["items"], args.select, args.choose)
    current = {t["id"]: t for t in fetch_txns(args, pid, aid)}
    before = fetch_account(args, pid, aid)
    plan_rows, todo = [], []
    for item, action, ops in picks:
        for op in ops:
            problem = precheck(op, current)
            if problem and not args.force:
                plan_rows.append([item["n"], describe(op), "SKIP: " + problem])
            else:
                plan_rows.append([item["n"], describe(op), "ready" + (f" (forced: {problem})" if problem else "")])
                todo.append((item, op))
    print(md_table(["#", "Action", "Check"], plan_rows))
    if not args.yes:
        print("\nDry run. Nothing changed. Add --yes to execute.")
        return
    if not todo:
        print("\nNothing to do.")
        return
    created_ids, results = [], {}
    updates = [{"id": op["id"], **op["set"]} for _, op in todo if op["op"] == "update"]
    if updates:
        r = api(args, "PATCH", f"/plans/{pid}/transactions", {"transactions": updates})
        for t in r["data"]["transactions"]:
            results[t["id"]] = t
    creates = []
    for _, op in todo:
        if op["op"] == "create":
            body = {k: v for k, v in op["set"].items() if k != "category_name"}
            body.setdefault("account_id", aid)
            body.setdefault("approved", True)
            creates.append(body)
    if creates:
        r = api(args, "POST", f"/plans/{pid}/transactions", {"transactions": creates})
        created_ids = r["data"].get("transaction_ids", [])
        for t in r["data"].get("transactions", []):
            results[t["id"]] = t
    for _, op in todo:
        if op["op"] == "delete":
            r = api(args, "DELETE", f"/plans/{pid}/transactions/{op['id']}")
            results[op["id"]] = r["data"]["transaction"]
    # verify against fresh data
    after_tx = {t["id"]: t for t in fetch_txns(args, pid, aid)}
    after = fetch_account(args, pid, aid)
    rows = []
    for item, op in todo:
        ok, note = check_end_state(op, after_tx, created_ids)
        rows.append([item["n"], describe(op), "OK" if ok else "FAILED", note])
    print("\nResult (verified against YNAB):")
    print(md_table(["#", "Action", "Status", "Note"], rows))
    print()
    print(balances_table(before, after))
    print(f"\nAPI requests used: {REQUESTS}")
    log_action(b, args.set, "agent", rows)


def check_end_state(op, current, created_ids=()):
    if op["op"] == "delete":
        return (op["id"] not in current), ""
    if op["op"] == "update":
        t = current.get(op["id"])
        if not t:
            return False, "missing"
        bad = [k for k, v in op["set"].items() if t.get(k) != v and not (k == "cleared" and t.get(k) == "reconciled")]
        return (not bad), ("differs: " + ", ".join(f"{k}={t.get(k)}" for k in bad)) if bad else ""
    s = op["set"]
    hits = [t for t in current.values() if t["date"] == s["date"] and t["amount"] == s["amount"]
            and (not created_ids or t["id"] in created_ids)]
    if not hits:
        hits = [t for t in current.values() if t["date"] == s["date"] and t["amount"] == s["amount"]]
    if not hits:
        return False, "not found"
    t = hits[0]
    notes = []
    if t["cleared"] == "uncleared" and s.get("cleared") in ("cleared", "reconciled"):
        notes.append("not cleared")
    if s.get("category_id") is None and t.get("category_id"):
        notes.append(f"YNAB set category '{t['category_name']}' (not requested)")
    elif s.get("category_id") and t.get("category_id") != s["category_id"]:
        notes.append(f"category is '{t['category_name']}'")
    want_payee = s.get("payee_name") or ""
    if want_payee and (t.get("payee_name") or "").lower() != want_payee.lower():
        notes.append(f"payee is '{t.get('payee_name')}'")
    return ("not cleared" not in notes), "; ".join(notes)


def log_action(b, set_name, who, rows):
    d = private_dir(os.path.join(WORK, b["meta"]["account_id"][:8]))
    path = os.path.join(d, "actions.log")
    with open(path, "a") as f:
        f.write(json.dumps({"at": datetime.now().isoformat(timespec="seconds"), "set": set_name,
                            "by": who, "rows": rows}) + "\n")
    os.chmod(path, 0o600)


def cmd_verify(args):
    b, s = load_set(args.buckets, args.set)
    pid, aid = b["meta"]["plan_id"], b["meta"]["account_id"]
    picks = chosen_ops(s["items"], args.select, args.choose)
    current = {t["id"]: t for t in fetch_txns(args, pid, aid)}
    rows = []
    for item, action, ops in picks:
        for op in ops:
            ok, note = check_end_state(op, current)
            rows.append([item["n"], describe(op), "OK" if ok else "NOT DONE", note])
    print(md_table(["#", "Expected", "Status", "Note"], rows))
    done = sum(r[2] == "OK" for r in rows)
    print(f"\n{done}/{len(rows)} done.")
    log_action(b, args.set, "user", rows)


def cmd_reconcile(args):
    plan, acct = resolve(args)
    tx = fetch_txns(args, plan["id"], acct["id"])
    cleared = [t for t in tx if t["cleared"] == "cleared"]
    a = fetch_account(args, plan["id"], acct["id"])
    print(f"{len(cleared)} cleared transactions -> reconciled. Cleared balance: {money(a['cleared_balance'])}")
    print("Note: the API does not set YNAB's 'last reconciled' date or create an adjustment. "
          "The Reconcile button in YNAB does both.")
    if not args.yes:
        print("\nDry run. Nothing changed. Add --yes to execute.")
        return
    for i in range(0, len(cleared), 200):
        chunk = [{"id": t["id"], "cleared": "reconciled"} for t in cleared[i:i + 200]]
        api(args, "PATCH", f"/plans/{plan['id']}/transactions", {"transactions": chunk})
    left = sum(t["cleared"] == "cleared" for t in fetch_txns(args, plan["id"], acct["id"]))
    print(f"Done. Cleared-but-not-reconciled remaining: {left}")


# ---------------------------------------------------------------- main
def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--token-file")
    p.add_argument("--keychain", help="macOS Keychain service name")
    sub = p.add_subparsers(dest="cmd", required=True)

    c = sub.add_parser("config")
    c.add_argument("--set", nargs="*", help="key=value (token_file, keychain_service, plan, account)")
    sub.add_parser("check")
    c = sub.add_parser("accounts")
    c.add_argument("--plan")
    for name in ("snapshot", "balance", "reconcile"):
        c = sub.add_parser(name)
        c.add_argument("--plan")
        c.add_argument("--account")
        if name == "snapshot":
            c.add_argument("--out")
        if name == "balance":
            c.add_argument("--bank-balance", help="bank's current balance as shown by the bank")
        if name == "reconcile":
            c.add_argument("--yes", action="store_true")
    c = sub.add_parser("diff")
    c.add_argument("old")
    c.add_argument("new")
    for name in ("checklist", "apply", "verify"):
        c = sub.add_parser(name)
        c.add_argument("--buckets", required=True)
        c.add_argument("--set", required=True)
        c.add_argument("--select", help="item numbers, e.g. 1,2,5, or 'all'. Default: all, or only the --choose items")
        c.add_argument("--choose", help="per-item action override, e.g. 3=delete,4=clear")
        if name == "apply":
            c.add_argument("--yes", action="store_true", help="execute (default is dry run)")
            c.add_argument("--force", action="store_true", help="ignore precheck problems")

    args = p.parse_args()
    {"config": cmd_config, "check": cmd_check, "accounts": cmd_accounts, "snapshot": cmd_snapshot,
     "diff": cmd_diff, "balance": cmd_balance, "checklist": cmd_checklist, "apply": cmd_apply,
     "verify": cmd_verify, "reconcile": cmd_reconcile}[args.cmd](args)


if __name__ == "__main__":
    main()
