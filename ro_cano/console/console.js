"use strict";

const $ = id => document.getElementById(id);
const fmt = (n, digits = 2) => n == null ? "—" : n.toLocaleString("en-GB", {maximumFractionDigits: digits});
const time = t => t ? new Date(t * 1000).toISOString().slice(0, 16).replace("T", " ") + " UTC" : "—";
let token = "", busy = false, target = null;

function text(parent, selector, value) {
  parent.querySelector(selector).textContent = value;
}

function fields(parent, pairs) {
  for (const [label, value] of pairs) {
    const dt = document.createElement("dt"), dd = document.createElement("dd");
    dt.textContent = label;
    dd.textContent = value;
    const field = document.createElement("div");
    field.append(dt, dd);
    parent.append(field);
  }
}

function render(rows) {
  const expanded = new Set([...document.querySelectorAll("article:has(details[open])")].map(a => a.id));
  const runners = $("runners");
  runners.replaceChildren();
  if (!rows.length) runners.textContent = "No active paper sessions. Check the runner service.";
  for (const r of rows) {
    const article = $("runner").content.firstElementChild.cloneNode(true);
    article.id = "runner-" + r.id;
    article.querySelector("details").open = expanded.has(article.id);
    const [base, quote] = r.market.split(" ").at(-1).split("/");
    const w = r.wallet, s = r.paper_settings, risk = s.risk;
    const blocked = r.paused && r.pause_reason !== "manual";
    text(article, ".name", r.strategy);
    text(article, ".state", !r.paused ? "Running" : blocked ? "Risk pause" : "Paused");
    article.querySelector(".state").classList.toggle("paused", r.paused);
    text(article, ".market", r.market + " · " + (r.online ? "Worker online" : "No recent heartbeat") +
      " · Last candle: " + time(r.candle_t));
    fields(article.querySelector(".wallet"), [
      ["Cash · " + quote, fmt(w.cash)], ["Units · " + base, fmt(w.units, 8)],
      ["Equity at last decision · " + quote, fmt(r.equity)], ["Realized P&L · " + quote, fmt(w.realized_profit)]
    ]);
    text(article, ".decision", r.t ? time(r.t) + " · " + r.side + (r.reason ? " — " + r.reason : "") : "No decisions yet");
    text(article, ".pending", blocked ? r.pause_reason + " · Review in CLI" :
      r.pending + (r.pending === 1 ? " pending order" : " pending orders"));
    const action = article.querySelector(".action");
    action.textContent = r.paused ? "Resume" : "Pause";
    action.disabled = blocked;
    action.onclick = () => {
      if (busy) return;
      target = r;
      $("question").textContent = action.textContent + " " + r.strategy + "?";
      $("consequence").textContent = r.paused ? "This runner can make new paper decisions. Cancelled orders stay cancelled." :
        "This cancels pending paper orders for this runner only. Its wallet stays unchanged.";
      $("accept").textContent = action.textContent;
      $("confirm").returnValue = "cancel";
      $("confirm").showModal();
    };
    fields(article.querySelector(".settings"), [
      ["Starting cash · " + quote, fmt(s.capital)], ["Lookback", fmt(s.lookback) + " min"],
      ["Fee", fmt(s.policy.fee * 100, 4) + "%"], ["Slippage", fmt(s.policy.slippage_bps) + " bps"],
      ["Max drawdown", fmt(risk.max_drawdown_pct) + "%"], ["Daily loss limit", fmt(risk.max_daily_loss_pct) + "%"],
      ["Max buy", fmt(risk.max_buy_percentage) + "%"], ["Minimum equity · " + quote, fmt(risk.minimum_value)],
      ["Minimum order · " + quote, fmt(s.policy.minimum_order_value)], ["Buy cap · " + quote, fmt(risk.max_buy_value)]
    ]);
    const orders = article.querySelector(".orders");
    if (!r.orders.length) orders.textContent = "No paper orders yet.";
    for (const order of r.orders) {
      const row = document.createElement("p");
      row.textContent = time(order.decision_t) + " · " + order.side + " " + fmt(order.percentage) + "% · " +
        order.state + (order.notional == null ? "" : " · " + fmt(order.notional) + " " + quote + " · Fee " + fmt(order.fee)) +
        (order.reason ? " — " + order.reason : "");
      orders.append(row);
    }
    runners.append(article);
  }
  $("updated").textContent = "Updated " + new Date().toLocaleTimeString();
}

function lock(message = "") {
  token = "";
  target = null;
  $("runners").replaceChildren();
  $("dashboard").hidden = $("lock").hidden = true;
  $("login").hidden = false;
  $("message").textContent = message;
  $("code").focus();
}

async function request(path, data) {
  const headers = {Authorization: "Bearer " + token};
  if (data) headers["Content-Type"] = "application/json";
  const response = await fetch("/api/" + path, {
    headers, method: data ? "POST" : "GET", body: JSON.stringify(data),
    cache: "no-store", credentials: "omit", redirect: "error", signal: AbortSignal.timeout(8000)
  });
  if (response.status === 401) lock("Check the access code from the current terminal.");
  if (response.status === 409) return false;
  if (!response.ok) throw new Error();
  return response.json();
}

async function update(change) {
  if (busy || !token || $("confirm").open) return;
  busy = true;
  $("lock").disabled = $("refresh").disabled = true;
  $("message").textContent = "";
  try {
    if (change) {
      const response = await request(change.paused ? "resume" : "pause", {id: change.id, t: change.t});
      $("message").textContent = response ? change.strategy + (change.paused ? " resumed." : " paused.") :
        "Session changed or risk pause active. No change made.";
    }
    const rows = await request("status");
    render(rows);
    $("login").hidden = true;
    $("dashboard").hidden = $("lock").hidden = false;
  } catch {
    if (token) {
      $("message").textContent = change ? "Could not verify the result. Refresh before trying again." : "Cannot reach the console. Check the terminal and retry.";
      $("updated").textContent = "Data may be stale.";
      document.querySelectorAll(".action").forEach(button => button.disabled = true);
      if ($("dashboard").hidden) token = "";
    }
  } finally {
    busy = false;
    $("lock").disabled = $("refresh").disabled = false;
  }
}

$("login").onsubmit = event => {
  event.preventDefault();
  if (busy) return;
  token = $("code").value.trim();
  $("code").value = "";
  update();
};
$("lock").onclick = () => lock();
$("refresh").onclick = () => update();
$("confirm").onclose = () => {
  if ($("confirm").returnValue === "confirm") update(target);
  target = null;
};
setInterval(() => { if (!document.hidden && !document.querySelector("article :focus")) update(); }, 15000);
