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
    const cats = {}, incTx = [], savings = Array(12).fill(0);
    const z = () => Array(12).fill(0);
    let skippedInternal = 0;

    for (const t of tx) {
      if (t.ym < start) continue;
      const mi = t.ym - start;
      if (/^starting balance$/i.test(t.payee)) continue;
      // Transfers between accounts (credit card payments, savings, loans) are not expenses → skip
      if (/^transfer\s*:/i.test(t.payee) && !t.cat) {
        const target = t.payee.replace(/^transfer\s*:\s*/i, "");
        if (SAVINGS_RE.test(target)) savings[mi] -= t.amt; else skippedInternal++;
        continue;
      }
      if (t.group === "Inflow" || /ready to assign|to be budgeted/i.test(t.cat)) {
        incTx.push({ payee: t.payee || "Unknown source", mi, amt: t.amt }); continue;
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
      c.type = c.active >= 10 && c.cv < 0.35 ? "fixed" : "flex";
      return c;
    }).filter(c => Math.abs(c.total) >= 1).sort((a, b) => a.group.localeCompare(b.group) || b.total - a.total);

    return { cats: list, income, savings, histLabels, projLabels, skippedInternal, txCount: tx.length };
  }

  const defaultScenario = () => ({ pct: {}, type: {}, raise: 0, raiseMonth: 0, extra: 0, extraMonth: -1,
    inflation: 0, flexAll: 0, oneTimeIncome: false, fixedMode: "avg", events: [], start: 0, goal: 0 });

  function catValue(c, i, S) {
    const type = S.type[c.id] || c.type;
    if (type === "once" || type === "exclude") return 0;
    const base = type === "fixed" && S.fixedMode === "run" ? c.run : c.m[i];
    return base * (1 + (S.pct[c.id] || 0) / 100) * (type === "flex" ? (1 + S.inflation / 100) * (1 + (S.flexAll || 0) / 100) : 1);
  }

  function project(A, S) {
    const avgPay = A.income.recurring.reduce((a, b) => a + b, 0) / 12;
    const inc = [], exp = [], fixed = [], flex = [], ev = [], byCat = {};
    A.cats.forEach(c => (byCat[c.id] = 0));
    for (let i = 0; i < 12; i++) {
      let x = A.income.recurring[i] * (i >= S.raiseMonth ? 1 + S.raise / 100 : 1);
      if (S.oneTimeIncome) x += A.income.oneTime[i];
      x += S.extraMonth < 0 ? S.extra / 12 : S.extraMonth === i ? S.extra : 0;
      let e = 0, f = 0, fl = 0, evx = 0;
      for (const c of A.cats) {
        const v = catValue(c, i, S); byCat[c.id] += v; e += v;
        ((S.type[c.id] || c.type) === "fixed" ? (f += v) : (fl += v));
      }
      for (const v of S.events) if (+v.month === i) {
        if (v.kind === "income") x += +v.amount || 0;
        else if (v.kind === "gap") x -= avgPay * (+v.amount || 1);
        else evx += +v.amount || 0;
      }
      inc.push(x); exp.push(e + evx); fixed.push(f); flex.push(fl); ev.push(evx);
    }
    const net = inc.map((v, i) => v - exp[i]);
    let run = S.start; const cum = net.map(v => (run += v));
    const sum = a => a.reduce((p, q) => p + q, 0);
    return { inc, exp, fixed, flex, ev, net, cum, byCat, totals: { inc: sum(inc), exp: sum(exp), net: sum(net), fixed: sum(fixed), flex: sum(flex) } };
  }

  function actual(A) {
    const inc = A.income.recurring.map((v, i) => v + A.income.oneTime[i]);
    const exp = [...Array(12)].map((_, i) => A.cats.reduce((a, c) => a + c.m[i], 0));
    const net = inc.map((v, i) => v - exp[i]); let r = 0;
    return { inc, exp, net, cum: net.map(v => (r += v)), total: net.reduce((a, b) => a + b, 0) };
  }

  /* Sankey flows: income sources → Total income → categories → payees (top N payees, rest "Other").
     mode "actual" = last 12 months from the file; "projected" = current scenario. */
  function flows(A, S, mode, topN = 4) {
    const proj = mode === "projected", P = proj ? project(A, S) : null;
    const inc = {}, add = (o, k, v) => { if (v > 0.5) o[k] = (o[k] || 0) + v; };
    const recTot = A.income.recurring.reduce((a, b) => a + b, 0);
    let recFactor = 1;
    if (proj && recTot) {
      const avgPay = recTot / 12;
      let scaled = A.income.recurring.reduce((a, v, i) => a + v * (i >= S.raiseMonth ? 1 + S.raise / 100 : 1), 0);
      S.events.forEach(v => { if (v.kind === "gap") scaled -= avgPay * (+v.amount || 1); });
      recFactor = Math.max(0, scaled) / recTot;
    }
    for (const [src, x] of Object.entries(A.income.sources)) {
      if (!proj) add(inc, src, x.total);
      else if (x.recurring) add(inc, src, x.total * recFactor);
      else if (S.oneTimeIncome) add(inc, src, x.total);
    }
    if (proj) {
      add(inc, "Extra expected income", S.extra);
      S.events.forEach(v => v.kind === "income" && add(inc, v.name || "Windfall", +v.amount || 0));
    }
    // category → payee amounts
    const catPay = {};
    for (const c of A.cats) {
      const total = proj ? P.byCat[c.id] : c.total;
      if (total <= 0.5) continue;
      const pos = Object.entries(c.payees).filter(([, v]) => v > 0), posSum = pos.reduce((a, [, v]) => a + v, 0) || 1;
      catPay[c.name] = catPay[c.name] || {};
      pos.forEach(([p, v]) => add(catPay[c.name], p, total * v / posSum));
    }
    if (proj) S.events.forEach(v => v.kind === "expense" && add((catPay["Planned events"] ||= {}), v.name || "Event", +v.amount || 0));
    const payTot = {};
    Object.values(catPay).forEach(o => Object.entries(o).forEach(([p, v]) => (payTot[p] = (payTot[p] || 0) + v)));
    const top = new Set(Object.entries(payTot).sort((a, b) => b[1] - a[1]).slice(0, topN).map(([p]) => p));
    const links = [], node = {};
    const link = (from, to, flow) => { if (flow > 0.5) { links.push({ from, to, flow }); node[from] = (node[from] || 0) + flow; } };
    const incSum = Object.values(inc).reduce((a, b) => a + b, 0);
    let expSum = 0;
    Object.entries(inc).forEach(([k, v]) => link("i:" + k, "b:Total income", v));
    for (const [cat, o] of Object.entries(catPay)) {
      const ct = Object.values(o).reduce((a, b) => a + b, 0); expSum += ct;
      link("b:Total income", "c:" + cat, ct);
      const grouped = {};
      Object.entries(o).forEach(([p, v]) => add(grouped, top.has(p) ? p : "Other", v));
      Object.entries(grouped).forEach(([p, v]) => link("c:" + cat, "p:" + p, v));
    }
    if (incSum >= expSum) link("b:Total income", "s:Saved", incSum - expSum);
    else link("s:Drawn from savings", "b:Total income", expSum - incSum);
    const sums = {}; links.forEach(l => { sums[l.to] = (sums[l.to] || 0) + l.flow; });
    Object.keys(sums).forEach(k => (node[k] = Math.max(node[k] || 0, sums[k])));
    return { links, node, topPayees: [...top], income: incSum, expenses: expSum };
  }

  const api = { flows, parseCSV, analyze, project, actual, defaultScenario, catValue };
  if (typeof module !== "undefined") module.exports = api; else root.YnabProjection = api;
})(this);
