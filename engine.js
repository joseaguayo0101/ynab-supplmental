/* ynab_projection engine: parses a YNAB register export and projects the next 12 months.
   Pure functions, no DOM. Works in browser (window.YnabProjection) and Node (module.exports). */
(function (root) {
  const MON = ["Jan","Feb","Mar","Apr","May","Jun","Jul","Aug","Sep","Oct","Nov","Dec"];

  function parseCSV(t) {
    const rows = []; let row = [], f = "", q = false;
    for (let i = 0; i < t.length; i++) {
      const c = t[i];
      if (q) { if (c === '"') { if (t[i + 1] === '"') { f += '"'; i++; } else q = false; } else f += c; }
      else if (c === '"') q = true;
      else if (c === ",") { row.push(f); f = ""; }
      else if (c === "\n" || c === "\r") { if (c === "\r" && t[i + 1] === "\n") i++; row.push(f); rows.push(row); row = []; f = ""; }
      else f += c;
    }
    if (f || row.length) { row.push(f); rows.push(row); }
    return rows.filter(r => r.length > 1);
  }
  const num = s => { if (!s) return 0; const neg = /^\s*-|\(/.test(s); const v = parseFloat(String(s).replace(/[^0-9.]/g, "")) || 0; return neg ? -v : v; };

  const CARD_RE = /cc:|card|credit|visa|amex|mastercard/i;
  const SAVE_CAT_RE = /\bsavings?\b|emergency fund|invest|retire|401k|\bira\b|roth/i;
  const SAVINGS_RE = /saving|invest|brokerage|hysa|\bira\b|401k|roth|vanguard|fidelity|schwab|wealthfront|betterment|emergency fund/i;
  
  function analyze(text) {
    const R = parseCSV(text.replace(/^\uFEFF/, ""));
    if (!R.length) throw new Error("The file is empty.");
    const h = R[0].map(x => x.trim().toLowerCase());
    const ix = n => h.indexOf(n);
    const iA = ix("account"), iD = ix("date"), iP = ix("payee"), iCG = ix("category group/category"),
          iG = ix("category group"), iC = ix("category"), iO = ix("outflow"), iI = ix("inflow"), iAmt = ix("amount");
    if (iD < 0 || (iO < 0 && iAmt < 0)) throw new Error("This doesn't look like a YNAB register export (expected Date and Outflow/Inflow columns).");

    const body = R.slice(1).filter(r => r[iD]);
    const parts = body.map(r => r[iD].trim().split(/[\/\-.]/).map(Number));
    const dmy = parts.some(p => p[0] <= 31 && p[0] > 12 && String(p[0]).length < 4);
    const tx = body.map((r, k) => {
      const p = parts[k]; let y, m;
      if (String(r[iD]).trim().match(/^\d{4}/)) { y = p[0]; m = p[1]; } else { y = p[2]; m = dmy ? p[1] : p[0]; }
      if (y < 100) y += 2000;
      const amt = iAmt >= 0 ? num(r[iAmt]) : num(r[iI]) - num(r[iO]);
      return { acct: iA >= 0 ? r[iA].trim() : "", ym: y * 12 + (m - 1), payee: iP >= 0 ? r[iP].trim() : "",
               group: iG >= 0 ? r[iG].trim() : "", cat: iC >= 0 ? r[iC].trim() : "",
               full: iCG >= 0 ? r[iCG].trim() : "", amt };
    }).filter(t => !isNaN(t.ym));
    if (!tx.length) throw new Error("No dated transactions found.");

    const end = Math.max(...tx.map(t => t.ym)), start = end - 11;
    const label = ym => `${MON[ym % 12]} '${String(Math.floor(ym / 12)).slice(2)}`;
    const histLabels = [...Array(12)].map((_, i) => label(start + i));
    const projLabels = [...Array(12)].map((_, i) => label(end + 1 + i));
    const accounts = new Set(tx.map(t => t.acct));
    const cats = {}, incTx = [], savings = Array(12).fill(0), xfers = {}, fromSav = Array(12).fill(0);
    const z = () => Array(12).fill(0);
    let skippedInternal = 0;

    for (const t of tx) {
      if (t.ym < start) continue;
      const mi = t.ym - start;
      if (/^starting balance$/i.test(t.payee)) continue;
      // Transfers between accounts (credit card payments, savings, loans) are not expenses → skip
      if (/^transfer\s*:/i.test(t.payee) && !t.cat) {
        const target = t.payee.replace(/^transfer\s*:\s*/i, "");
        skippedInternal++;
        if (accounts.has(target)) continue;                              // both sides in file → nets out
        const kind = SAVINGS_RE.test(target) ? "savings" : CARD_RE.test(target) ? "card" : "other";
        if (kind === "savings") savings[mi] -= t.amt;
        const x = (xfers[target] ||= { target, kind, total: 0, m: z() }); x.total -= t.amt; x.m[mi] -= t.amt;   // positive = leaving
        continue;
      }
      if (t.group === "Inflow" || /ready to assign|to be budgeted/i.test(t.cat)) {
        const p = t.payee || "Unknown source";
        if (SAVE_CAT_RE.test(p) || SAVINGS_RE.test(p)) { fromSav[mi] += t.amt; continue; }   // money pulled back out of savings
        incTx.push({ payee: p, mi, amt: t.amt }); continue;
      }
      const group = t.group || "Uncategorized", key = t.cat || "Uncategorized";
      const id = group + ": " + key;
      const c = (cats[id] ||= { id, group, name: key, m: z(), payees: {} });
      c.m[mi] -= t.amt;                                                  // spending positive, refunds net out
      const pn = t.payee || "Unknown payee";
      c.payees[pn] = (c.payees[pn] || 0) - t.amt;
    }

    // Income: deposits from a source seen in 6+ months = recurring; everything else = one-time
    const srcMonths = {};
    incTx.forEach(t => (srcMonths[t.payee] ||= new Set()).add(t.mi));
    const income = { recurring: z(), oneTime: z() };
    incTx.forEach(t => (srcMonths[t.payee].size >= 6 ? income.recurring : income.oneTime)[t.mi] += t.amt);
    income.fromSavings = fromSav;
    income.sources = {};
    incTx.forEach(t => { const x = (income.sources[t.payee] ||= { total: 0, recurring: srcMonths[t.payee].size >= 6 }); x.total += t.amt; });

    const list = Object.values(cats).map(c => {
      c.m = c.m.map(v => Math.round(v * 100) / 100);
      c.total = c.m.reduce((a, b) => a + b, 0);
      const act = c.m.filter(v => Math.abs(v) > 1);
      c.active = act.length;
      const mean = act.reduce((a, b) => a + b, 0) / (act.length || 1);
      const sd = Math.sqrt(act.reduce((a, b) => a + (b - mean) ** 2, 0) / (act.length || 1));
      c.cv = mean ? sd / Math.abs(mean) : 0;
      c.run = (c.m[9] + c.m[10] + c.m[11]) / 3;
      c.type = SAVE_CAT_RE.test(c.name) ? "savings" : c.active >= 10 && c.cv < 0.35 ? "fixed" : "flex";
      return c;
    }).filter(c => Math.abs(c.total) >= 1).sort((a, b) => a.group.localeCompare(b.group) || b.total - a.total);

    const cardOut = Object.values(xfers).filter(x => x.kind === "card").reduce((a, x) => a + Math.max(0, x.total), 0);
    return { cats: list, income, savings, xfers: Object.values(xfers), cardOut, histLabels, projLabels, skippedInternal, txCount: tx.length };
  }

  const defaultScenario = () => ({ pct: {}, type: {}, raise: 0, raiseMonth: 0, extra: 0, extraMonth: -1,
    inflation: 0, flexAll: 0, oneTimeIncome: false, fixedMode: "avg", events: [], start: 0, goal: 0, goalMonth: 11 });

  function catValue(c, i, S) {
    const type = S.type[c.id] || c.type;
    if (type === "once" || type === "exclude") return 0;
    if (type === "savings") return c.m[i] * (1 + (S.pct[c.id] || 0) / 100);
    const base = type === "fixed" && S.fixedMode === "run" ? c.run : c.m[i];
    return base * (1 + (S.pct[c.id] || 0) / 100) * (type === "flex" ? (1 + S.inflation / 100) * (1 + (S.flexAll || 0) / 100) : 1);
  }

  function project(A, S) {
    const inc = [], exp = [], fixed = [], flex = [], ev = [], planned = [], byCat = {};
    A.cats.forEach(c => (byCat[c.id] = 0));
    for (let i = 0; i < 12; i++) {
      let x = A.income.recurring[i] * (i >= S.raiseMonth ? 1 + S.raise / 100 : 1);
      if (S.oneTimeIncome) x += A.income.oneTime[i];
      x += S.extraMonth < 0 ? S.extra / 12 : S.extraMonth === i ? S.extra : 0;
      let e = 0, f = 0, fl = 0, evx = 0, pl = 0;
      for (const c of A.cats) {
        const v = catValue(c, i, S), ty = S.type[c.id] || c.type; byCat[c.id] += v;
        if (ty === "savings") { pl += v; continue; }                    // savings categories aren't spending
        e += v; ty === "fixed" ? (f += v) : (fl += v);
      }
      const pay = A.income.recurring[i] * (i >= S.raiseMonth ? 1 + S.raise / 100 : 1);
      for (const v of S.events) {
        const m = +v.month, amt = Math.max(0, +v.amount || 0);
        if (v.kind === "gap") { if (i >= m) x -= pay * Math.max(0, Math.min(1, m + amt - i)); }
        else if (m === i) v.kind === "income" ? (x += amt) : (evx += amt);
      }
      inc.push(x); exp.push(e + evx); fixed.push(f); flex.push(fl); ev.push(evx); planned.push(pl);
    }
    const net = inc.map((v, i) => v - exp[i]);
    let run = S.start; const cum = net.map(v => (run += v));
    const sum = a => a.reduce((p, q) => p + q, 0);
    return { inc, exp, fixed, flex, ev, planned, net, cum, byCat, totals: { inc: sum(inc), exp: sum(exp), net: sum(net), fixed: sum(fixed), flex: sum(flex), planned: sum(planned) } };
  }

  function actual(A) {
    const inc = A.income.recurring.map((v, i) => v + A.income.oneTime[i]);
    const exp = [...Array(12)].map((_, i) => A.cats.reduce((a, c) => a + (c.type === "savings" ? 0 : c.m[i]), 0));
    const xout = [...Array(12)].map((_, i) => A.xfers.filter(x => x.kind !== "savings").reduce((a, x) => a + x.m[i], 0));
    const net = inc.map((v, i) => v - exp[i] - xout[i]); let r = 0;
    return { inc, exp, xout, net, cum: net.map(v => (r += v)), total: net.reduce((a, b) => a + b, 0) };
  }

  /* Money-flow graph for the Sankey. Five ordered columns, every column sorted largest → smallest:
     0 income sources · 1 total income · 2 where it went (Spending / Savings / Card payments / Other transfers / Left over)
     3 spending categories + savings destinations · 4 payees (top N by name, the rest as "Other", always last).
     mode "actual" = last 12 months from the file; "projected" = current scenario. */
  function flows(A, S, mode, topN = 4) {
    const proj = mode === "projected", P = proj ? project(A, S) : null;
    const typeOf = c => (S.type && S.type[c.id]) || c.type;
    const nodes = {}, links = [];
    const node = (id, label, col, kind) => (nodes[id] ||= { id, label, col, kind, value: 0 });
    const link = (s, t, v) => { if (v > 0.5) { links.push({ s, t, v }); nodes[s].value += v; } };
    const desc = (a, b) => b[1] - a[1];

    // ---- income sources
    const inc = {}, add = (o, k, v) => { if (v > 0.5) o[k] = (o[k] || 0) + v; };
    const recTot = A.income.recurring.reduce((a, b) => a + b, 0);
    let recFactor = 1;
    if (proj && recTot) {
      let scaled = 0;
      A.income.recurring.forEach((v, i) => {
        let p = v * (i >= S.raiseMonth ? 1 + S.raise / 100 : 1);
        S.events.forEach(e => { if (e.kind === "gap" && i >= +e.month) p -= p * Math.max(0, Math.min(1, +e.month + Math.max(0, +e.amount || 0) - i)); });
        scaled += p;
      });
      recFactor = Math.max(0, scaled) / recTot;
    }
    for (const [src, x] of Object.entries(A.income.sources)) {
      if (!proj) add(inc, src, x.total);
      else if (x.recurring) add(inc, src, x.total * recFactor);
      else if (S.oneTimeIncome) add(inc, src, x.total);
    }
    if (proj) {
      add(inc, "Extra expected income", S.extra);
      S.events.forEach(v => v.kind === "income" && add(inc, v.name || "Windfall", Math.max(0, +v.amount || 0)));
    }

    // ---- spending categories → payees, savings categories → savings
    const catPay = {}, saveDest = {};
    for (const c of A.cats) {
      const ty = typeOf(c), total = proj ? P.byCat[c.id] : c.total;
      if (total <= 0.5) continue;
      if (ty === "savings") { add(saveDest, c.name + " category", total); continue; }
      const pos = Object.entries(c.payees).filter(([, v]) => v > 0), ps = pos.reduce((a, [, v]) => a + v, 0) || 1;
      const o = (catPay[c.id] = { label: c.name, pay: {} });
      pos.forEach(([p, v]) => add(o.pay, p, total * v / ps));
    }
    if (proj) S.events.forEach(v => v.kind === "expense" &&
      add((catPay["ev"] ||= { label: "Planned events", pay: {} }).pay, v.name || "Event", Math.max(0, +v.amount || 0)));

    // ---- transfers (actual only): never spending, but they explain where the rest went
    const sourcesIn = {}; let cards = 0, other_ = 0;
    if (!proj) add(sourcesIn, "Withdrawn from savings", A.income.fromSavings.reduce((a, b) => a + b, 0));
    if (!proj) for (const x of A.xfers) {
      if (x.kind === "savings") x.total >= 0 ? add(saveDest, x.target, x.total) : add(sourcesIn, "From " + x.target, -x.total);
      else if (x.total < 0) add(sourcesIn, "From " + x.target, -x.total);
      else if (x.kind === "card") cards += x.total;
      else other_ += x.total;
    }

    const spend = Object.values(catPay).reduce((a, o) => a + Object.values(o.pay).reduce((x, y) => x + y, 0), 0);
    const saved = Object.values(saveDest).reduce((a, b) => a + b, 0);
    const incTotal = Object.values(inc).reduce((a, b) => a + b, 0) + Object.values(sourcesIn).reduce((a, b) => a + b, 0);
    let left = incTotal - spend - saved - cards - other_;
    if (left < -0.5) add(sourcesIn, proj ? "Shortfall (drawn from savings)" : "From account balance", -left), left = 0;

    // ---- build graph in sorted order. Anything at or below 2% of total income is grouped into an "Other" node
    //      (always last in its column); grouped nodes carry a members list for the tooltip.
    const th = 0.02 * incTotal, sumE = a => a.reduce((x, e) => x + e[1], 0);
    const split = list => { const big = [], small = []; list.sort(desc).forEach(e => (e[1] > th ? big : small).push(e)); return [big, small]; };
    const other = (id, label, col, members) => { const n = node(id, label, col, "other"); n.members = members.map(e => [e[0], e[1]]); return n; };

    node("total", Object.keys(sourcesIn).length ? "Total in" : "Total income", 1, "total");
    const [bi, si] = split([...Object.entries(inc).map(([k, v]) => [k, v, "income"]), ...Object.entries(sourcesIn).map(([k, v]) => [k, v, "draw"])]);
    bi.forEach(([k, v, kind]) => { node("i:" + k, k, 0, kind); link("i:" + k, "total", v); });
    if (si.length) { other("i:~other", "Other income", 0, si); link("i:~other", "total", sumE(si)); }

    const bucketList = [
      ["Spending", spend, "b:spend", "spend"],
      [proj ? "Planned savings" : "Moved to savings", saved, "b:save", "save"],
      ["Credit card payments", cards, "b:card", "card"],
      ["Other transfers out", other_, "b:other", "xfer"],
      [proj ? "Left over (unassigned)" : "Left in account", Math.max(0, left), "b:left", "left"],
    ].filter(e => e[1] > 0.5);
    const [bb, sb] = split(bucketList);
    bb.forEach(([label, v, id, kind]) => { node(id, label, 2, kind); link("total", id, v); });
    if (sb.length) { other("b:~other", "Other", 2, sb); link("total", "b:~other", sumE(sb)); }
    const shown = new Set(bb.map(e => e[2]));

    // categories (children of Spending)
    const agg = {};                                             // source node → payee → amount
    const addAgg = (src, p, v) => { (agg[src] ||= {}); agg[src][p] = (agg[src][p] || 0) + v; };
    const payTot = {};
    if (shown.has("b:spend")) {
      const catList = Object.entries(catPay).map(([id, o]) => [o.label, Object.values(o.pay).reduce((a, b) => a + b, 0), id, o]);
      const [bc, sc] = split(catList);
      bc.forEach(([label, v, id]) => { node("c:" + id, label, 3, "cat"); link("b:spend", "c:" + id, v); });
      if (sc.length) { other("c:~other", "Other categories", 3, sc); link("b:spend", "c:~other", sumE(sc)); }
      const big = new Set(bc.map(e => e[2]));
      catList.forEach(([, , id, o]) => Object.entries(o.pay).forEach(([p, v]) => {
        addAgg(big.has(id) ? "c:" + id : "c:~other", p, v); payTot[p] = (payTot[p] || 0) + v; }));
    }
    if (shown.has("b:save")) {
      const [bd, sd] = split(Object.entries(saveDest));
      bd.forEach(([k, v]) => { node("d:" + k, k, 3, "savedest"); link("b:save", "d:" + k, v); });
      if (sd.length) { other("d:~other", "Other savings", 3, sd); link("b:save", "d:~other", sumE(sd)); }
      if (bd.length === 1 && !sd.length) {                       // a single destination just repeats its parent → drop it
        const id = "d:" + bd[0][0]; delete nodes[id]; for (let i = links.length - 1; i >= 0; i--) if (links[i].t === id) links.splice(i, 1);
        nodes["b:save"].value = bd[0][1];
      }
    }
    // payees: top N by name, only if above 2%; the rest → Other
    const top = Object.entries(payTot).sort(desc).filter(([, v]) => v > th).slice(0, topN).map(([p]) => p);
    top.forEach(p => node("p:" + p, p, 4, "payee"));
    const restP = Object.entries(payTot).filter(([p]) => !top.includes(p));
    if (restP.length) other("p:~other", "Other payees", 4, restP);
    Object.entries(agg).forEach(([src, o]) => {
      const g = {};
      Object.entries(o).forEach(([p, v]) => add(g, top.includes(p) ? "p:" + p : "p:~other", v));
      Object.entries(g).forEach(([t, v]) => link(src, t, v));
    });
    // sinks have no outgoing links → value = inflow
    links.forEach(l => { const t = nodes[l.t]; t.inflow = (t.inflow || 0) + l.v; });
    Object.values(nodes).forEach(n => (n.value = Math.max(n.value, n.inflow || 0)));
    const cols = [0, 1, 2, 3, 4].map(c => Object.values(nodes).filter(n => n.col === c && n.value > 0.5));
    // column 3 follows its parent's order in column 2 (fewer crossings): savings destinations sit next to their bucket
    const bOrder = cols[2].map(n => n.id), parent = {};
    links.forEach(l => { if (nodes[l.t].col === 3) parent[l.t] = l.s; });
    cols[3] = cols[3].map((n, i) => [n, i]).sort((a, b) => bOrder.indexOf(parent[a[0].id]) - bOrder.indexOf(parent[b[0].id]) || a[1] - b[1]).map(x => x[0]);
    const earned = Object.values(inc).reduce((a, b) => a + b, 0);
    return { cols, links, nodes, topPayees: top, earned, drawn: incTotal - earned, income: incTotal, spending: spend, saved, cards, other: other_, left: Math.max(0, left) };
  }

  const api = { flows, parseCSV, analyze, project, actual, defaultScenario, catValue };
  if (typeof module !== "undefined") module.exports = api; else root.YnabProjection = api;
})(this);
