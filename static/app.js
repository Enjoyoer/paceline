"use strict";

const SVG = "http://www.w3.org/2000/svg";
const PLOT = { width: 300, height: 150 };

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

function card(quota, capturedAt) {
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
  article.append(
    element("h2", quota.label),
    element("p", verdict(result), "verdict"),
    plot(result),
    range,
    facts,
  );
  if (Date.parse(quota.window_end) <= Date.now()) {
    article.append(element("p", "This quota has reset since the snapshot.", "ended"));
  }
  return article;
}

function summarize(snapshot) {
  const total = snapshot.quotas.length;
  const over = snapshot.quotas.filter((quota) => isOver(pace(quota, snapshot.captured_at))).length;
  if (over === 0) return total === 1 ? "Your quota is within pace" : `All ${total} quotas are within pace`;
  if (total === 1) return "Your quota is over pace";
  return `${over} of ${total} quotas ${over === 1 ? "is" : "are"} over pace`;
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
    const cards = snapshot.quotas.map((quota) => card(quota, snapshot.captured_at));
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
