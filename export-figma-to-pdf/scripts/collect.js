// Read-only use_figma script: finds the pages to export, their order and the
// prototype links between them. It changes nothing in the file.
//
// Before running, replace __NODE_ID__ with the node-id from the link
// ("6795-676" -> "6795:676"), or with "" when the link has no node-id.
// Returns one JSON object; save it as plan.json next to the downloaded pages.

const TARGET = "__NODE_ID__";
const PAGE_TYPES = new Set(["FRAME", "COMPONENT", "INSTANCE"]);
const CLICK = new Set(["ON_CLICK", "ON_PRESS", "ON_MOUSE_UP", "ON_MOUSE_DOWN"]);

const isSlides = figma.editorType === "slides";
const skipped = [];      // top-level items left out, with the reason
const problems = [];     // things the user may need to decide

// ---- 1. candidate pages --------------------------------------------------
let scope, candidates = [], orderSource;
const sectionOf = new Map();   // page id -> section name

if (isSlides) {
  // Figma Slides: slides live in a grid; the grid order is the deck order.
  const grid = figma.getSlideGrid();
  scope = { type: "SLIDE_DECK", name: figma.root.name };
  let wanted = null;
  if (TARGET) {
    const n = await figma.getNodeByIdAsync(TARGET);
    if (n && n.type === "SLIDE") wanted = new Set([n.id]);
    else if (n && n.type === "SLIDE_ROW") wanted = new Set(n.children.map(c => c.id));
  }
  for (const row of grid) for (const s of row) {
    if (wanted && !wanted.has(s.id)) continue;
    if (s.isSkippedSlide) { skipped.push({ id: s.id, name: s.name, reason: "skipped slide" }); continue; }
    if (!s.visible) { skipped.push({ id: s.id, name: s.name, reason: "hidden" }); continue; }
    candidates.push(s);
  }
  orderSource = "slide grid";
} else {
  let node = TARGET ? await figma.getNodeByIdAsync(TARGET) : figma.currentPage;
  if (!node) throw new Error("Node " + TARGET + " not found");
  let page = node;
  while (page && page.type !== "PAGE") page = page.parent;
  if (page) await figma.setCurrentPageAsync(page);
  scope = { type: node.type, id: node.id, name: node.name };

  const pool = node.type === "PAGE" || node.type === "SECTION" ? node.children : [node];
  const visit = (n, section) => {
    if (!n.visible) { skipped.push({ id: n.id, name: n.name, reason: "hidden" }); return; }
    if (n.type === "SECTION") { n.children.forEach(c => visit(c, n.name)); return; }
    if (!PAGE_TYPES.has(n.type)) { skipped.push({ id: n.id, name: n.name, reason: "type " + n.type }); return; }
    if (section) sectionOf.set(n.id, section);
    candidates.push(n);
  };
  pool.forEach(c => visit(c, node.type === "SECTION" ? node.name : null));

  // Locked pages are exported too, so a top-level component instance (an
  // annotation card, a sticker) could pass as a page. Keep instances only when
  // they have the size of the regular frames.
  const key = n => Math.round(n.width) + "x" + Math.round(n.height);
  const count = {};
  candidates.filter(n => n.type !== "INSTANCE").forEach(n => { count[key(n)] = (count[key(n)] || 0) + 1; });
  const common = Object.keys(count).sort((a, b) => count[b] - count[a])[0];
  if (common) {
    const odd = candidates.filter(n => n.type === "INSTANCE" && key(n) !== common);
    for (const n of odd)
      skipped.push({ id: n.id, name: n.name, reason: "instance " + key(n) + ", pages are " + common });
    if (odd.length)
      problems.push(odd.length + " top-level instance(s) of another size left out; check they are not pages");
    candidates = candidates.filter(n => !odd.includes(n));
  }
}

// ---- 2. order --------------------------------------------------------------
const num = n => { const m = /^\s*(\d+)/.exec(n.name); return m ? +m[1] : null; };
if (!isSlides) {
  const nums = candidates.map(num);
  const all = nums.every(x => x !== null);
  const unique = new Set(nums).size === nums.length;
  if (all && unique) {
    candidates.sort((a, b) => num(a) - num(b));   // numeric, so 10 comes after 9
    orderSource = "number in name";
    const sorted = nums.slice().sort((a, b) => a - b);
    const gaps = [];
    for (let i = 1; i < sorted.length; i++)
      if (sorted[i] !== sorted[i - 1] + 1) gaps.push(sorted[i - 1] + "→" + sorted[i]);
    if (gaps.length) problems.push("Gaps in numbering: " + gaps.join(", "));
  } else {
    if (nums.some(x => x !== null)) {
      const dup = nums.filter((x, i) => x !== null && nums.indexOf(x) !== i);
      problems.push("Numbering is incomplete or repeated (" +
        nums.filter(x => x === null).length + " without a number" +
        (dup.length ? ", repeated: " + [...new Set(dup)].join(", ") : "") +
        "); order taken from the canvas position");
    }
    // Reading order on the canvas: rows top to bottom, then left to right.
    const box = n => n.absoluteBoundingBox;
    const minH = Math.min(...candidates.map(n => box(n).height));
    candidates.sort((a, b) => {
      const dy = box(a).y - box(b).y;
      return Math.abs(dy) > minH / 2 ? dy : box(a).x - box(b).x;
    });
    orderSource = "canvas position";
  }
}

const index = new Map(candidates.map((n, i) => [n.id, i]));

// ---- 3. prototype links ----------------------------------------------------
const links = [];
const unconverted = {};   // action type -> count
const dropped = [];       // links to pages that are not exported
const note = (k) => { unconverted[k] = (unconverted[k] || 0) + 1; };

function topPage(n) {
  while (n && !index.has(n.id)) n = n.parent;
  return n;
}
function shownWithin(n, root) {
  for (let p = n; p && p !== root; p = p.parent) if (p.visible === false) return false;
  return true;
}

for (const frame of candidates) {
  const fb = frame.absoluteBoundingBox;
  const nodes = [frame, ...frame.findAll(n => "reactions" in n && n.reactions.length > 0)];
  for (const n of nodes) {
    if (!("reactions" in n) || !n.reactions.length || !shownWithin(n, frame)) continue;
    const b = n.absoluteBoundingBox;
    if (!b) continue;
    const rect = { x: b.x - fb.x, y: b.y - fb.y, w: b.width, h: b.height };
    for (const r of n.reactions) {
      if (!r.trigger || !CLICK.has(r.trigger.type)) { if (r.trigger) note("trigger " + r.trigger.type); continue; }
      const actions = r.actions || (r.action ? [r.action] : []);
      for (const a of actions) {
        if (!a) continue;
        if (a.type === "URL") { links.push({ f: frame.id, ...rect, kind: "url", url: a.url }); continue; }
        if (a.type !== "NODE") { note(a.type); continue; }
        const nav = a.navigation;
        if (!["NAVIGATE", "SWAP", "SCROLL_TO", "OVERLAY"].includes(nav)) { note(nav); continue; }
        const dest = a.destinationId && await figma.getNodeByIdAsync(a.destinationId);
        const dpage = dest && topPage(dest);
        if (!dpage) {
          dropped.push({ from: frame.name, node: n.name, action: nav, to: dest ? dest.name : a.destinationId });
          continue;
        }
        let dy = 0;
        if (nav === "SCROLL_TO" && dest !== dpage)
          dy = dest.absoluteBoundingBox.y - dpage.absoluteBoundingBox.y;
        links.push({ f: frame.id, ...rect, kind: "page", d: dpage.id, dy });
      }
    }
  }
}

// ---- 4. result -------------------------------------------------------------
const sizes = new Set(candidates.map(n => Math.round(n.width) + "x" + Math.round(n.height)));
if (sizes.size > 1) problems.push("Pages have different sizes: " + [...sizes].join(", "));

const result = {
  file: figma.root.name,
  editor: figma.editorType,
  scope,
  orderSource,
  pages: candidates.map(n => ({ id: n.id, name: n.name, w: n.width, h: n.height,
                                section: sectionOf.get(n.id) || null })),
  links,
  skipped,
  unconverted,
  dropped,
  problems,
};
const size = JSON.stringify(result).length;
if (size > 200000) {
  // Too large to return in one go: drop the per-page names, keep the rest.
  result.pages = result.pages.map(p => ({ id: p.id, w: p.w, h: p.h, section: p.section }));
  result.problems.push("Page names omitted to keep the result small");
}
return result;
