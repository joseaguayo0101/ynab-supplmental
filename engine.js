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
  const CARD_RE = /cc:|card|credit|visa|amex|mastercard/i;
  const LOAN_RE = /loan|mortgage|home|auto|heloc|student/i;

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
      let key, group;
      const isXfer = /^transfer\s*:/i.test(t.payee) && !t.cat;
      if (isXfer) {
        const target = t.payee.replace(/^transfer\s*:\s*/i, "");
        if (accounts.has(target)) { skippedInternal++; continue; }       // both sides in file → not spending
        if (SAVINGS_RE.test(target)) { savings[mi] -= t.amt; continue; }  // money parked in savings
        group = "Transfers";
        key = CARD_RE.test(target) ? "Credit card payments" : LOAN_RE.test(target) ? "Loan & mortgage payments" : "Other transfers";
      } else if (t.group === "Inflow" || /ready to assign|to be budgeted/i.test(t.cat)) {
        incTx.push({ payee: t.payee, mi, amt: t.amt }); continue;
      } else {
        group = t.group || "Uncategorized"; key = t.cat || "Uncategorized";
      }
      const id = group + ": " + key;
      (cats[id] ||= { id, group, name: key, m: z() }).m[mi] -= t.amt;   // spending positive, refunds net out
    }

    // Income: deposits from a source seen in 6+ months = recurring; everything else = one-time
    const srcMonths = {};
    incTx.forEach(t => (srcMonths[t.payee] ||= new Set()).add(t.mi));
    const income = { recurring: z(), oneTime: z() };
    incTx.forEach(t => (srcMonths[t.payee].size >= 6 ? income.recurring : income.oneTime)[t.mi] += t.amt);

    const list = Object.values(cats).map(c => {
      c.m = c.m.map(v => Math.round(v * 100) / 100);
      c.total = c.m.reduce((a, b) => a + b, 0);
      const act = c.m.filter(v => Math.abs(v) > 1);
      c.active = act.length;
      const mean = act.reduce((a, b) => a + b, 0) / (act.length || 1);
      const sd = Math.sqrt(act.reduce((a, b) => a + (b - mean) ** 2, 0) / (act.length || 1));
      c.cv = mean ? sd / Math.abs(mean) : 0;
      c.run = (c.m[9] + c.m[10] + c.m[11]) / 3;
      c.type = c.active >= 10 && c.cv < 0.35 ? "fixed" : c.active <= 2 && c.group !== "Transfers" ? "once" : "flex";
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

  const api = { parseCSV, analyze, project, actual, defaultScenario, catValue };
  if (typeof module !== "undefined") module.exports = api; else root.YnabProjection = api;
})(this);
