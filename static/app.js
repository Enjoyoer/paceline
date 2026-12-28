"use strict";

const SVG = "http://www.w3.org/2000/svg";
const PLOT = { width: 300, height: 150 };
const TREND = { width: 300, height: 48 };
const HOUR = 3600000;
const WEEK = 7 * 24 * HOUR;

// Linear pace: the share of the limit that even use would have reached when the
// snapshot was captured. All results are percentages of the limit.
function pace(quota, capturedAt) {
  const start = Date.parse(quota.window_start);
  const end = Date.parse(quota.window_end);
  const expected = ((Date.parse(capturedAt) - start) / (end - start)) * 100;
  const used = (quota.used / quota.limit) * 100;
  return { expected, used, gap: used - expected };
}

function verdict({ used, gap }) {
  if (used >= 100) return "Limit reached";
  if (Math.abs(gap) < 1) return "On pace";
  const points = Math.round(Math.abs(gap));
  return `${points} ${points === 1 ? "point" : "points"} ${gap > 0 ? "over" : "under"} pace`;
}

const isOver = ({ used, gap }) => used >= 100 || gap >= 1;
const number = (value) => value.toLocaleString("en", { maximumFractionDigits: 3 });
const percent = (value) => `${number(Math.round(value))}%`;
const time = (value) =>
  new Date(value).toLocaleString("en", {
    month: "short",
    day: "numeric",
    year: "numeric",
    hour: "numeric",
    minute: "2-digit",
    timeZoneName: "short",
  });

function countdown(end) {
  const minutes = Math.ceil((end - Date.now()) / 60000);
  if (minutes <= 0) return "This quota has reset since the snapshot.";
  const [days, hours] = [Math.floor(minutes / 1440), Math.floor(minutes / 60) % 24];
  if (days) return `Resets in ${days}d ${hours}h`;
  return hours ? `Resets in ${hours}h ${minutes % 60}m` : `Resets in ${minutes}m`;
}

// Snapshot text only ever reaches the page through textContent or attributes.
function element(name, text, className) {
  const node = document.createElement(name);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function shape(name, attributes) {
  const node = document.createElementNS(SVG, name);
  for (const [key, value] of Object.entries(attributes)) node.setAttribute(key, value);
  return node;
}

function plot(result) {
  const { width, height } = PLOT;
  const x = (result.expected / 100) * width;
  const y = height - (Math.min(result.used, 100) / 100) * height;
  const paceY = height - (result.expected / 100) * height;
  const svg = shape("svg", {
    class: "plot",
    viewBox: `0 0 ${width} ${height}`,
    role: "img",
    "aria-label": `${percent(result.used)} used. An even pace would be ${percent(result.expected)}.`,
  });
  // Shape as well as color separates the two states.
  const marker = isOver(result)
    ? shape("path", { class: "marker", d: `M${x} ${y - 11}l11 11l-11 11l-11 -11z` })
    : shape("circle", { class: "marker", cx: x, cy: y, r: 9 });
  svg.append(
    shape("rect", { class: "field", width, height }),
    shape("line", { class: "pace", x1: 0, y1: height, x2: width, y2: 0 }),
    shape("line", { class: "gap", x1: x, y1: paceY, x2: x, y2: y }),
    marker,
  );
  return svg;
}

// Splits one quota's readings into runs that may be joined by a line. A new quota
// window, a drop, a snapshot without this quota or more than 6 hours without a
// reading starts a new run. The times of one window may wobble by up to 5 minutes.
function runs(id, history) {
  const result = [];
  let breaks = 0;
  let last;
  let first;
  let missing = false;
  for (const snapshot of history) {
    const quota = snapshot.quotas.find((item) => item.id === id);
    if (!quota) {
      missing = true;
      continue;
    }
    const at = Date.parse(snapshot.captured_at);
    const start = Date.parse(quota.window_start);
    const end = Date.parse(quota.window_end);
    const used = (quota.used / quota.limit) * 100;
    const shift = last && Math.max(Math.abs(start - first.start), Math.abs(end - first.end));
    const moved = last && (start >= last.end || shift > HOUR / 12);
    const point = { at, start, end, used };
    if (!last || moved) first = point;
    const broken = last && (moved || used < last.used);
    if (broken) breaks += 1;
    if (!last || broken || missing || at - last.at > 6 * HOUR) result.push([]);
    result.at(-1).push(point);
    last = point;
    missing = false;
  }
  return { lines: result, breaks };
}

function trend(id, history) {
  const box = element("div", undefined, "trend");
  if (!history) {
    box.append(element("p", "7-day trend unavailable."));
    return box;
  }
  const { lines, breaks } = runs(id, history);
  const shares = lines.flat().map((point) => point.used);
  if (shares.length === 0) {
    box.append(element("p", "No readings in the last 7 days."));
    return box;
  }
  const { width, height } = TREND;
  const now = Date.now();
  const place = ({ at, used }) => {
    const x = Math.min(1, Math.max(0, 1 - (now - at) / WEEK)) * width;
    return `${x.toFixed(1)} ${(height - (Math.min(used, 100) / 100) * height).toFixed(1)}`;
  };
  const joined = lines.filter((line) => line.length > 1).map((line) => `M${line.map(place).join("L")}`);
  const alone = lines.filter((line) => line.length === 1).map((line) => `M${place(line[0])}h0`);
  const svg = shape("svg", { viewBox: `0 0 ${width} ${height}`, "aria-hidden": "true" });
  svg.append(
    shape("rect", { class: "field", width, height }),
    shape("path", { d: joined.join("") }),
    shape("path", { class: "alone", d: alone.join("") }),
  );
  const ends = element("div", undefined, "window");
  ends.append(element("span", "7 days ago"), element("span", "Now"));
  const text =
    shares.length === 1
      ? `Last 7 days: one reading, ${percent(shares[0])} used.`
      : `Last 7 days: ${percent(Math.min(...shares))} to ${percent(Math.max(...shares))} used, ` +
        `latest ${percent(shares.at(-1))}, ${breaks} ${breaks === 1 ? "new window or drop" : "new windows or drops"}.`;
  box.append(element("p", text), svg, ends);
  return box;
}

function card(quota, capturedAt, history) {
  const result = pace(quota, capturedAt);
  const article = element("article", undefined, isOver(result) ? "over" : "");
  const range = element("div", undefined, "window");
  range.append(
    element("span", `Started ${time(quota.window_start)}`),
    element("span", `Resets ${time(quota.window_end)}`),
  );
  const facts = element("dl");
  for (const [term, value] of [
    ["Used", `${number(quota.used)} of ${number(quota.limit)} ${quota.unit}`],
    ["Share used", percent(result.used)],
    ["Even pace", percent(result.expected)],
  ]) {
    facts.append(element("dt", term), element("dd", value));
  }
  const end = Date.parse(quota.window_end);
  const left = element("p", countdown(end), "left");
  left.dataset.end = end;
  article.append(
    element("h2", quota.label),
    element("p", verdict(result), "verdict"),
    left,
    plot(result),
    range,
    facts,
    trend(quota.id, history),
  );
  return article;
}

function summarize(snapshot) {
  const total = snapshot.quotas.length;
  const over = snapshot.quotas.filter((quota) => isOver(pace(quota, snapshot.captured_at))).length;
  if (over === 0) return total === 1 ? "Your quota is within pace" : `All ${total} quotas are within pace`;
  if (total === 1) return "Your quota is over pace";
  return `${over} of ${total} quotas ${over === 1 ? "is" : "are"} over pace`;
}

// Null means the history could not be read. Made-up and real readings never mix.
async function readHistory(synthetic) {
  try {
    const response = await fetch("/api/history");
    if (!response.ok) return null;
    return (await response.json()).filter((snapshot) => snapshot.synthetic === synthetic);
  } catch {
    return null;
  }
}

async function show() {
  const summary = document.getElementById("summary");
  const captured = document.getElementById("captured");
  try {
    const response = await fetch("/api/snapshot");
    if (response.status === 204) {
      summary.textContent = "No snapshot yet";
      captured.textContent = "Send one as shown in the README, then reload this page.";
      return;
    }
    if (!response.ok) throw new Error("Unexpected response");
    const snapshot = await response.json();
    const history = await readHistory(snapshot.synthetic);
    const cards = snapshot.quotas.map((quota) => card(quota, snapshot.captured_at, history));
    document.getElementById("quotas").replaceChildren(...cards);
    summary.textContent = summarize(snapshot);
    captured.textContent = `Captured ${time(snapshot.captured_at)}`;
    document.getElementById("sample").hidden = !snapshot.synthetic;
    document.getElementById("legend").hidden = false;
  } catch {
    summary.textContent = "Snapshot unavailable";
    captured.textContent = "Check that Paceline is running, then reload this page.";
  }
}

show();
setInterval(() => {
  for (const left of document.querySelectorAll(".left")) {
    left.textContent = countdown(Number(left.dataset.end));
  }
}, 30000);
