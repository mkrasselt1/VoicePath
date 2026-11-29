"use strict";
// VoicePath Ablauf-Editor (Node-RED-artig). Ohne Fremdbibliotheken, ohne innerHTML.
(() => {
  const dataEl = document.getElementById("ed-data");
  if (!dataEl) return;
  const D = JSON.parse(dataEl.textContent);
  const CSRF = document.getElementById("ed-csrf").value;
  const G = D.geo;
  const NS = "http://www.w3.org/2000/svg";
  const svg = document.getElementById("ed-canvas");
  const props = document.getElementById("ed-props");
  const statusEl = document.getElementById("ed-status");
  const RE_TAG = /^[a-z0-9]{1,24}$/;
  const RE_PREFIX = /^\+\d{2,15}$/;
  const ENTRY = "__entry";
  const RE_DID = /^\+?[0-9]{1,16}$/;

  let flow = D.flow;
  flow.entry_xy = flow.entry_xy || [40, 40];
  flow.dids = flow.dids || [];
  let sel = null; // {kind: "node", id} | {kind: "wire", src, key}
  let dirty = false;
  const view = { x: 0, y: 0, k: 1 };
  const root = svgEl("g");
  svg.appendChild(root);

  // ------------------------------------------------------------ Hilfen
  function svgEl(tag, attrs = {}, text) {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text != null) e.textContent = text;
    return e;
  }
  function h(tag, attrs = {}, ...children) {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) {
      if (k === "class") e.className = v;
      else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
      else if (v === true) e.setAttribute(k, "");
      else if (v !== false && v != null) e.setAttribute(k, v);
    }
    for (const c of children) if (c != null) e.append(c);
    return e;
  }
  const byId = (id) => flow.nodes.find((n) => n.id === id);
  const didById = (id) => flow.dids.find((d) => d.id === id);
  const isEntry = (id) => id === ENTRY || !!didById(id);
  const promptLabel = (s) => (D.prompts.find((p) => p.slug === s) || { label: s || "–" }).label;
  const groupName = (id) => (D.groups.find((g) => g.id === id) || { name: "?" }).name;
  const listName = (id) => (D.lists.find((l) => l.id === id) || { name: "?" }).name;
  const short = (t, m = 28) => (t.length <= m ? t : t.slice(0, m - 1) + "…");
  const dayLabel = (d) => (D.days.find((x) => x[0] === d) || [d, d])[1];

  function setStatus(text, kind) {
    statusEl.textContent = text;
    statusEl.className = kind === "err" ? "status-err" : kind === "ok" ? "status-ok" : "muted";
  }
  function markDirty() {
    dirty = true;
    setStatus("Ungespeicherte Änderungen", "");
  }

  // ------------------------------------------------------------ Modell
  // Gleiche Regel wie vpschema.open_to_fallback: offener Ausgang -> Mensch-Fallback
  function openToFallback(type, key) {
    if (type === "entry") return true;
    return type.startsWith("ai_") && type !== "ai_say" && !(type === "ai_agent" && key === "done");
  }

  function ports(n) {
    switch (n.type) {
      case "announcement": case "tag": case "record": return [["next", "weiter"]];
      case "ringgroup": return [["next", "keine Annahme"]];
      case "timecheck": return [["match", "Zeit passt"], ["nomatch", "sonst"]];
      case "condition": return [["match", "ja"], ["nomatch", "nein"]];
      case "switch": return (n.rules || []).map((r, i) => ["r" + (i + 1), r.label || "Regel " + (i + 1)]).concat([["else", "sonst"]]);
      case "dial_out": return [["callee", "Angerufener"], ["next", "nicht verbunden"]];
      case "menu":
        return Object.keys(n.options || {}).sort().map((k) => ["opt:" + k, "Taste " + k]).concat([["default", "keine Eingabe"]]);
      case "ai_say": return [["done", "weiter"]];
      case "ai_intake": return [["done", "erfasst"], ["human", "will Mensch"], ["fail", "Fehler/Abbruch"]];
      case "ai_agent": return [["done", "beendet"], ["human", "an Mensch"], ["fail", "Fehler/Abbruch"]];
      case "ai_route": return (n.categories || []).map((c) => ["cat:" + c.key, c.key]).concat([["unclear", "unklar/Fehler"]]);
      default: return [];
    }
  }
  const isAI = (n) => n && n.type && (n.type.startsWith("ai_") || n.type === "switch");
  // Bahnen: Anrufer-Seite (vom Eingang) und Angerufenen-Seite (vom Ausgang "Angerufener"), wie vpschema.flow_lanes
  function lanes() {
    const walk = (starts, skipCallee) => {
      const seen = new Set(), todo = starts.filter((s) => s && byId(s));
      while (todo.length) {
        const cur = todo.pop();
        if (seen.has(cur)) continue;
        seen.add(cur);
        const n = byId(cur);
        for (const [key] of ports(n)) {
          if (skipCallee && n.type === "dial_out" && key === "callee") continue;
          const t = getT(cur, key);
          if (t && byId(t)) todo.push(t);
        }
      }
      return seen;
    };
    return {
      caller: walk([flow.entry].concat(flow.dids.map((d) => d.next)), true),
      callee: walk(flow.nodes.filter((n) => n.type === "dial_out").map((n) => n.callee), false),
    };
  }
  function getT(src, key) {
    if (src === ENTRY) return flow.entry || "";
    if (didById(src)) return didById(src).next || "";
    const n = byId(src);
    if (isAI(n)) return (n.out || {})[key] || "";
    return key.startsWith("opt:") ? (n.options || {})[key.slice(4)] || "" : n[key] || "";
  }
  function setT(src, key, v) {
    if (src === ENTRY) { flow.entry = v; return; }
    if (didById(src)) { didById(src).next = v; return; }
    const n = byId(src);
    if (isAI(n)) { n.out = n.out || {}; n.out[key] = v; return; }
    if (key.startsWith("opt:")) n.options[key.slice(4)] = v; else n[key] = v;
  }
  const nodeH = (cnt) => Math.max(64, 24 + G.portGap * cnt);
  const portY = (y, hh, i, cnt) => y + hh / 2 + (i - (cnt - 1) / 2) * G.portGap;
  function geom(id) {
    if (id === ENTRY) return { x: flow.entry_xy[0], y: flow.entry_xy[1], w: G.entryW, h: G.entryH };
    const d = didById(id);
    if (d) return { x: d.x, y: d.y, w: G.entryW, h: G.entryH };
    const n = byId(id);
    return { x: n.x, y: n.y, w: G.nodeW, h: nodeH(ports(n).length) };
  }
  function summary(n) {
    switch (n.type) {
      case "announcement": return promptLabel(n.prompt);
      case "ringgroup": return `${groupName(n.group)} · ${n.ring_time} s × ${n.rounds}`;
      case "timecheck": {
        const r = (n.rules || [])[0];
        if (!r) return "keine Regeln";
        const d = r.days.length > 1 ? `${dayLabel(r.days[0])}–${dayLabel(r.days[r.days.length - 1])}` : dayLabel(r.days[0] || "");
        return `${d} ${r.from}–${r.to}` + (n.rules.length > 1 ? ` (+${n.rules.length - 1})` : "");
      }
      case "menu": return "Tasten " + (Object.keys(n.options || {}).sort().join(", ") || "–");
      case "tag": return (n.tags || []).map((t) => "#" + t).join(", ");
      case "condition": {
        const neg = n.negate ? "nicht " : "";
        if (n.kind === "tag") return n.negate ? `hat #${n.tag || ""} nicht` : "hat #" + (n.tag || "");
        if (n.kind === "caller_prefix") return "Nummer " + neg + (n.prefixes || []).join(", ");
        if (n.kind === "anonymous") return "Anrufer " + neg + "anonym";
        if (n.kind === "caller_list") return neg + "auf Liste " + listName(n.list);
        return groupName(n.group) + " " + neg + "besetzt?";
      }
      case "switch": return (n.rules || []).map((r) => r.label).join(" · ");
      case "dial_out": {
        const d = D.destinations.find((x) => x.id === n.destination);
        return (d ? d.name : "Ziel fehlt") + " · " + (n.cli === "caller" ? "zeigt Anrufer" : n.cli === "own" ? "zeigt Hauptnr." : "zeigt " + n.cli.slice(4));
      }
      case "connect": return "Angerufener + Anrufer verbinden";
      case "reject": return "Angerufener legt auf";
      case "record": return n.mode === "call" ? "Gespräch mitschneiden"
        : `Nachricht${n.prompt ? "" : " sofort"}, max. ${n.max_seconds} s` + (n.transcribe ? ((n.notify || []).length ? ` → ${(n.notify || []).length} Empf.` : ", Transkript") : "");
      case "ai_say": return "„" + (n.text || "") + "“";
      case "ai_intake": return "Felder: " + (n.fields || []).map((f) => f.key).join(", ");
      case "ai_route": return "→ " + (n.categories || []).map((c) => c.key).join(", ");
      case "ai_agent": return `max. ${n.max_turns} Runden`;
      case "voicemail": return "Box 100";
      default: return "";
    }
  }
  function wirePath(px, py, tx, ty) {
    const dx = Math.max(50, Math.abs(tx - px) / 2);
    return `M${px},${py} C${px + dx},${py} ${tx - dx},${ty} ${tx},${ty}`;
  }
  function firstPrompt() {
    const p = D.prompts.find((x) => x.slug !== "agent-bestaetigen");
    return p ? p.slug : "";
  }
  function addNode(type, x, y) {
    const max = flow.nodes.reduce((m, n) => Math.max(m, parseInt(n.id.slice(1), 10) || 0), 0);
    const id = "n" + (max + 1);
    const g0 = D.groups.length ? D.groups[0].id : 0;
    const n = { id, type, label: D.types[type], x: Math.max(0, Math.round(x)), y: Math.max(0, Math.round(y)) };
    const defaults = {
      announcement: { prompt: firstPrompt(), next: "" },
      ringgroup: { group: g0, ring_time: 30, rounds: 2, between_prompt: "", next: "" },
      timecheck: { rules: [{ days: ["mon", "tue", "wed", "thu", "fri"], from: "07:00", to: "18:00" }], match: "", nomatch: "" },
      menu: { prompt: firstPrompt(), options: { 1: "" }, timeout: 5, tries: 2, default: "" },
      tag: { tags: ["wichtig"], next: "" },
      condition: { kind: "group_available", negate: false, group: g0, match: "", nomatch: "" },
      switch: { rules: [{ label: "VIP", kind: "tag", tag: "vip", negate: false }, { label: "Anonym", kind: "anonymous", negate: false }],
        out: { r1: "", r2: "", else: "" } },
      dial_out: { destination: D.destinations.length ? D.destinations[0].id : 0, cli: "caller", ring_time: 30, callee: "", next: "" },
      connect: {},
      reject: {},
      record: { mode: "message", prompt: "", max_seconds: 120, silence: 5, transcribe: false, notify: [], attach: true, next: "" },
      ai_say: { text: "Bitte bleiben Sie in der Leitung, wir verbinden Sie.", tags: [], out: { done: "" } },
      ai_intake: {
        intro: "Ich nehme kurz Ihre Angaben auf, damit wir Ihnen schnell helfen können.",
        fields: [{ key: "standort", question: "Wo genau stehen Sie?" }, { key: "kennzeichen", question: "Wie lautet Ihr Kennzeichen?" },
          { key: "problem", question: "Was ist passiert?" }],
        tags: ["panne", "unfall"], max_turns: 10, out: { done: "", human: "", fail: "" },
      },
      ai_route: {
        question: "Bitte sagen Sie mir kurz, worum es geht.",
        categories: [{ key: "panne", description: "Panne, Fahrzeug fährt nicht mehr" }, { key: "unfall", description: "Unfall" },
          { key: "sonstiges", description: "Rechnung, Termin oder Sonstiges" }],
        tags: [], out: { "cat:panne": "", "cat:unfall": "", "cat:sonstiges": "", unclear: "" },
      },
      ai_agent: {
        intro: "Wie kann ich Ihnen helfen?",
        instructions: "Beantworte allgemeine Fragen zu unserem Abschleppdienst. Bei konkreten Einsätzen verbinde mit einem Mitarbeiter (status human).",
        max_turns: 12, max_seconds: 300, tags: [], out: { done: "", human: "", fail: "" },
      },
      voicemail: { prompt: "" },
      hangup: {},
    };
    Object.assign(n, defaults[type] || {});
    flow.nodes.push(n);
    if (!flow.entry) flow.entry = id;
    sel = { kind: "node", id };
    markDirty();
    render();
    showProps();
  }
  function addDid(x, y) {
    const max = flow.dids.reduce((m, d) => Math.max(m, parseInt(d.id.slice(1), 10) || 0), 0);
    const id = "e" + (max + 1);
    flow.dids.push({ id, number: "", label: "Neue Rufnummer", next: "", x: Math.max(0, Math.round(x)), y: Math.max(0, Math.round(y)) });
    sel = { kind: "node", id };
    markDirty();
    render();
    showProps();
  }
  function deleteDid(id) {
    flow.dids = flow.dids.filter((d) => d.id !== id);
    sel = null;
    markDirty();
    render();
    showProps();
  }
  function deleteNode(id) {
    flow.nodes = flow.nodes.filter((n) => n.id !== id);
    for (const n of flow.nodes) {
      for (const k of ["next", "match", "nomatch", "default", "callee"]) if (n[k] === id) n[k] = "";
      if (n.options) for (const k of Object.keys(n.options)) if (n.options[k] === id) n.options[k] = "";
      if (n.out) for (const k of Object.keys(n.out)) if (n.out[k] === id) n.out[k] = "";
    }
    if (flow.entry === id) flow.entry = "";
    for (const d of flow.dids) if (d.next === id) d.next = "";
    sel = null;
    markDirty();
    render();
    showProps();
  }

  // ------------------------------------------------------------ Zeichnen
  function render() {
    root.setAttribute("transform", `translate(${view.x},${view.y}) scale(${view.k})`);
    root.replaceChildren();
    const wires = svgEl("g"), nodesG = svgEl("g"), labels = svgEl("g");
    root.append(wires, nodesG, labels);

    const L = lanes();
    const drawWire = (src, key, px, py, tgt, label, type) => {
      const isSel = sel && sel.kind === "wire" && sel.src === src && sel.key === key;
      const callee = L.callee.has(src) || (type === "dial_out" && key === "callee");
      if (tgt && byId(tgt)) {
        const g = geom(tgt);
        const d = wirePath(px, py, g.x, g.y + g.h / 2);
        const hit = svgEl("path", { d, class: "edge-hit" });
        hit.addEventListener("pointerdown", (ev) => {
          ev.stopPropagation();
          sel = { kind: "wire", src, key };
          svg.focus();
          render();
          showProps();
        });
        wires.append(svgEl("path", { d, class: "edge" + (callee ? " callee" : "") + (isSel ? " selected" : "") }), hit);
      } else {
        const inCallee = L.callee.has(src);
        const fb = type !== "did" && !inCallee && openToFallback(type, key);
        const txt = type === "did" ? "wie „alle anderen“" : inCallee ? "verbinden" : fb ? "Mensch (Fallback)" : "Ende";
        wires.append(
          svgEl("path", { d: `M${px},${py} L${px + 36},${py}`, class: "edge end" }),
          svgEl("circle", { cx: px + 42, cy: py, r: 5, class: "end-dot" + (fb ? " fb" : "") }),
          svgEl("text", { x: px + 50, y: py + 4, class: "end-label" + (fb ? " fb" : "") }, txt),
        );
      }
      if (label) labels.append(svgEl("text", { x: px + 10, y: py - 7, class: "edge-label" }, label));
    };

    const eg = geom(ENTRY);
    drawWire(ENTRY, "entry", eg.x + eg.w, eg.y + eg.h / 2, flow.entry, "", "entry");
    for (const d of flow.dids) drawWire(d.id, "next", d.x + G.entryW, d.y + G.entryH / 2, d.next, "", "did");
    for (const n of flow.nodes) {
      const ps = ports(n), g = geom(n.id);
      ps.forEach(([key, label], i) => drawWire(n.id, key, g.x + g.w, portY(g.y, g.h, i, ps.length), getT(n.id, key), label, n.type));
    }
    nodesG.append(nodeEl(ENTRY, "entry", "Eingang", flow.dids.length ? "Alle anderen Nummern" : "Anruf kommt an", "", [["entry", ""]]));
    for (const d of flow.dids) {
      nodesG.append(nodeEl(d.id, "entry" + (RE_DID.test(d.number) ? "" : " invalid"), "Eingang " + short(d.number || "?", 18), short(d.label || "", 20), "", [["next", ""]]));
    }
    for (const n of flow.nodes) {
      const lane = L.callee.has(n.id) ? (L.caller.has(n.id) ? " lane-both" : " lane-callee") : "";
      const bad = L.callee.has(n.id) && !D.calleeTypes.includes(n.type) ? " invalid" : "";
      nodesG.append(nodeEl(n.id, n.type + lane + bad, D.types[n.type], short(n.label || n.id), short(summary(n), 32), ports(n)));
    }
  }

  function nodeEl(id, type, typeLabel, title, sum, ps) {
    const g = geom(id);
    const isSel = sel && sel.kind === "node" && sel.id === id;
    const grp = svgEl("g", { class: `node t-${type}${isSel ? " selected" : ""}`, "data-node": id });
    grp.append(
      svgEl("rect", { x: g.x, y: g.y, width: g.w, height: g.h, rx: 8 }),
      svgEl("text", { x: g.x + 12, y: g.y + 18, class: "n-type" }, typeLabel),
      svgEl("text", { x: g.x + 12, y: g.y + 37, class: "n-title" }, title),
      svgEl("text", { x: g.x + 12, y: g.y + 54, class: "n-sum" }, sum),
    );
    if (!isEntry(id)) grp.append(svgEl("circle", { cx: g.x, cy: g.y + g.h / 2, r: 6, class: "port in" }));
    ps.forEach(([key], i) => {
      const cy = portY(g.y, g.h, i, ps.length);
      const c = svgEl("circle", { cx: g.x + g.w, cy, r: 7, class: "port out" });
      c.addEventListener("pointerdown", (ev) => startWire(ev, id, key, g.x + g.w, cy));
      grp.append(c);
    });
    grp.addEventListener("pointerdown", (ev) => startDrag(ev, id));
    return grp;
  }

  // ------------------------------------------------------------ Interaktion
  function toCanvas(ev) {
    const r = svg.getBoundingClientRect();
    return { x: (ev.clientX - r.left - view.x) / view.k, y: (ev.clientY - r.top - view.y) / view.k };
  }
  function track(onMove, onUp) {
    const move = (ev) => onMove(ev);
    const up = (ev) => {
      window.removeEventListener("pointermove", move);
      window.removeEventListener("pointerup", up);
      onUp(ev);
    };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  }
  function startDrag(ev, id) {
    ev.stopPropagation();
    ev.preventDefault();
    svg.focus();
    const g = geom(id), p0 = toCanvas(ev);
    const off = { x: p0.x - g.x, y: p0.y - g.y };
    let moved = false;
    track((e) => {
      const p = toCanvas(e);
      const nx = Math.max(0, Math.round(p.x - off.x)), ny = Math.max(0, Math.round(p.y - off.y));
      if (Math.abs(nx - g.x) + Math.abs(ny - g.y) < 3 && !moved) return;
      moved = true;
      if (id === ENTRY) flow.entry_xy = [nx, ny];
      else Object.assign(didById(id) || byId(id), { x: nx, y: ny });
      render();
    }, () => {
      if (moved) markDirty();
      sel = { kind: "node", id };
      render();
      showProps();
    });
  }
  function startWire(ev, src, key, px, py) {
    ev.stopPropagation();
    ev.preventDefault();
    const temp = svgEl("path", { class: "edge temp" });
    root.appendChild(temp);
    track((e) => {
      const p = toCanvas(e);
      temp.setAttribute("d", wirePath(px, py, p.x, p.y));
    }, (e) => {
      temp.remove();
      const hit = document.elementFromPoint(e.clientX, e.clientY);
      const target = hit && hit.closest ? hit.closest("[data-node]") : null;
      const tid = target ? target.getAttribute("data-node") : "";
      if (tid && !isEntry(tid) && tid !== src) setT(src, key, tid);
      else if (!tid) setT(src, key, "");
      else return;
      markDirty();
      render();
      showProps();
    });
  }
  svg.addEventListener("pointerdown", (ev) => {
    svg.focus();
    sel = null;
    render();
    showProps();
    const start = { x: ev.clientX - view.x, y: ev.clientY - view.y };
    track((e) => {
      view.x = e.clientX - start.x;
      view.y = e.clientY - start.y;
      root.setAttribute("transform", `translate(${view.x},${view.y}) scale(${view.k})`);
    }, () => {});
  });
  svg.addEventListener("wheel", (ev) => {
    ev.preventDefault();
    const r = svg.getBoundingClientRect();
    const cx = ev.clientX - r.left, cy = ev.clientY - r.top;
    const k2 = Math.min(2, Math.max(0.3, view.k * (ev.deltaY < 0 ? 1.1 : 1 / 1.1)));
    view.x = cx - (cx - view.x) * (k2 / view.k);
    view.y = cy - (cy - view.y) * (k2 / view.k);
    view.k = k2;
    render();
  }, { passive: false });
  svg.addEventListener("keydown", (ev) => {
    if (ev.key !== "Delete" && ev.key !== "Backspace") return;
    ev.preventDefault();
    if (sel && sel.kind === "wire") {
      setT(sel.src, sel.key, "");
      sel = null;
      markDirty();
      render();
      showProps();
    } else if (sel && sel.kind === "node" && didById(sel.id)) {
      if (window.confirm(`Eingang „${didById(sel.id).label}“ löschen?`)) deleteDid(sel.id);
    } else if (sel && sel.kind === "node" && sel.id !== ENTRY) {
      const n = byId(sel.id);
      if (window.confirm(`Knoten „${n.label}“ löschen?`)) deleteNode(sel.id);
    }
  });
  svg.addEventListener("dragover", (ev) => ev.preventDefault());
  svg.addEventListener("drop", (ev) => {
    ev.preventDefault();
    const type = ev.dataTransfer.getData("text/plain");
    const p = toCanvas(ev);
    if (type === "did") { addDid(p.x - G.entryW / 2, p.y - G.entryH / 2); return; }
    if (!D.types[type]) return;
    addNode(type, p.x - G.nodeW / 2, p.y - 30);
  });
  document.querySelectorAll(".pal-item").forEach((item) => {
    const type = item.getAttribute("data-type");
    item.addEventListener("dragstart", (ev) => ev.dataTransfer.setData("text/plain", type));
    const addCentered = () => {
      const r = svg.getBoundingClientRect();
      if (type === "did") { addDid((40 - view.x) / view.k, (r.height / 2 - view.y) / view.k); return; }
      addNode(type, (r.width / 2 - view.x) / view.k - G.nodeW / 2, (r.height / 3 - view.y) / view.k);
    };
    item.addEventListener("click", addCentered);
    item.addEventListener("keydown", (ev) => { if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); addCentered(); } });
  });

  // ------------------------------------------------------------ Eigenschaften-Panel
  function field(label, input, hint) {
    return h("label", { class: "pfield" }, h("span", {}, label), input, hint ? h("small", { class: "muted" }, hint) : null);
  }
  function text(n, key, label, max = 60) {
    const i = h("input", { value: n[key] || "", maxlength: max });
    i.addEventListener("input", () => { n[key] = i.value; markDirty(); render(); });
    return field(label, i);
  }
  function number(n, key, label, min, max) {
    const i = h("input", { type: "number", min, max, value: n[key] });
    i.addEventListener("input", () => { const v = parseInt(i.value, 10); if (!Number.isNaN(v)) { n[key] = v; markDirty(); render(); } });
    return field(`${label} (${min}–${max})`, i);
  }
  function select(n, key, label, options, numeric = false, onChange = null) {
    const s = h("select", {});
    for (const [v, l] of options) {
      const o = h("option", { value: String(v) }, l);
      if (String(n[key]) === String(v)) o.selected = true;
      s.append(o);
    }
    s.addEventListener("change", () => {
      n[key] = numeric ? parseInt(s.value, 10) : s.value;
      markDirty();
      render();
      if (onChange) onChange();
    });
    return field(label, s);
  }
  const promptOptions = (optional) => (optional ? [["", "– keine –"]] : []).concat(D.prompts.map((p) => [p.slug, p.label]));
  const groupOptions = () => D.groups.map((g) => [g.id, g.name]);
  // Auswahl der Rufnummern-Liste (Bedingung und Regel der Weiche); ohne Listen ein Hinweis
  function listSelect(n) {
    if (!D.lists.length) return [h("p", { class: "flash warn" }, "Noch keine Rufnummern-Listen: erst unter Team → Rufnummern-Listen anlegen.")];
    return [select(n, "list", "Rufnummern-Liste", D.lists.map((l) => [l.id, l.name]), true)];
  }
  function listInput(n, key, label, re, hint) {
    const i = h("input", { value: (n[key] || []).join(", ") });
    const warn = h("small", { class: "status-err" });
    i.addEventListener("input", () => {
      const vals = i.value.split(",").map((x) => x.trim()).filter(Boolean);
      const bad = vals.filter((x) => !re.test(x));
      warn.textContent = bad.length ? "Ungültig: " + bad.join(", ") : "";
      n[key] = vals.filter((x) => re.test(x));
      markDirty();
      render();
    });
    const f = field(label, i, hint);
    f.append(warn);
    return f;
  }

  function rulesEditor(n) {
    const box = h("div", { class: "rules" });
    (n.rules || []).forEach((r, idx) => {
      const days = h("div", { class: "days" });
      for (const [d, l] of D.days) {
        const cb = h("input", { type: "checkbox", checked: r.days.includes(d) });
        cb.addEventListener("change", () => {
          r.days = D.days.map((x) => x[0]).filter((x) => (x === d ? cb.checked : r.days.includes(x)));
          markDirty(); render();
        });
        days.append(h("label", { class: "check" }, cb, l));
      }
      const from = h("input", { type: "time", value: r.from });
      const to = h("input", { type: "time", value: r.to });
      from.addEventListener("input", () => { r.from = from.value; markDirty(); render(); });
      to.addEventListener("input", () => { r.to = to.value; markDirty(); render(); });
      const del = h("button", { type: "button", class: "danger", onclick: () => { n.rules.splice(idx, 1); markDirty(); render(); showProps(); } }, "Regel entfernen");
      box.append(h("div", { class: "rule" }, days, h("div", { class: "row" }, from, h("span", {}, "bis"), to), del));
    });
    box.append(h("button", { type: "button", onclick: () => {
      n.rules.push({ days: ["mon", "tue", "wed", "thu", "fri"], from: "07:00", to: "18:00" });
      markDirty(); render(); showProps();
    } }, "+ Regel"));
    return box;
  }
  function keysEditor(n) {
    const box = h("div", { class: "days" });
    for (const k of "1234567890") {
      const cb = h("input", { type: "checkbox", checked: k in (n.options || {}) });
      cb.addEventListener("change", () => {
        if (cb.checked) n.options[k] = n.options[k] || ""; else delete n.options[k];
        markDirty(); render();
      });
      box.append(h("label", { class: "check" }, cb, k));
    }
    return field("Aktive Tasten (je Taste ein Ausgang)", box);
  }

  function showProps() {
    props.replaceChildren();
    if (!sel) {
      props.append(h("p", { class: "muted" }, "Knoten oder Verbindung auswählen."));
      return;
    }
    if (sel.kind === "wire") {
      props.append(h("h2", {}, "Verbindung"),
        h("button", { type: "button", class: "danger", onclick: () => { setT(sel.src, sel.key, ""); sel = null; markDirty(); render(); showProps(); } }, "Verbindung löschen"));
      return;
    }
    if (sel.id === ENTRY) {
      props.append(h("h2", {}, "Eingang: alle anderen Nummern"), h("p", { class: "muted" },
        "Hier starten Anrufe auf Nummern ohne eigenen Eingang. Weitere Eingänge je Rufnummer: „Eingang (Nummer)“ aus der Palette ziehen."));
      return;
    }
    const d = didById(sel.id);
    if (d) {
      const num = h("input", { value: d.number, maxlength: 24, placeholder: "+4930123456 oder 030 123456", inputmode: "tel" });
      const warn = h("small", { class: "status-err" });
      const check = () => {
        const v = num.value.replace(/[\s/()-]/g, "");
        const dup = flow.dids.some((x) => x !== d && x.number.replace(/[\s/()-]/g, "") === v);
        warn.textContent = !RE_DID.test(v) ? "Nur Ziffern, optional mit + am Anfang" : dup ? "Diese Nummer hat schon einen Eingang" : "";
      };
      num.addEventListener("input", () => { d.number = num.value.replace(/[\s/()-]/g, ""); check(); markDirty(); render(); });
      const fNum = field("Angerufene Rufnummer", num, "Egal ob +49…, 0049… oder 0…, alle Schreibweisen werden erkannt. Kurze Durchwahlen gehen auch.");
      fNum.append(warn);
      check();
      props.append(h("h2", {}, "Eingang je Rufnummer"), text(d, "label", "Bezeichnung (z. B. Pannenhotline)"), fNum,
        h("p", { class: "muted small" }, "Ist der Ausgang offen, laufen Anrufe auf diese Nummer wie „alle anderen Nummern“. Welche Nummer tatsächlich ankam, steht bei jedem Anruf im Zeitverlauf."),
        h("hr"), h("button", { type: "button", class: "danger", onclick: () => {
          if (window.confirm(`Eingang „${d.label}“ löschen?`)) deleteDid(d.id);
        } }, "Eingang löschen"));
      return;
    }
    const n = byId(sel.id);
    if (!n) return;
    props.append(h("h2", {}, D.types[n.type]), text(n, "label", "Bezeichnung"));
    switch (n.type) {
      case "announcement":
        props.append(select(n, "prompt", "Ansage", promptOptions(false)));
        break;
      case "ringgroup":
        props.append(select(n, "group", "Rufgruppe", groupOptions(), true), number(n, "ring_time", "Klingeldauer pro Runde, Sekunden", 10, 180),
          number(n, "rounds", "Klingelrunden", 1, 10), select(n, "between_prompt", "Ansage zwischen den Runden", promptOptions(true)));
        break;
      case "timecheck":
        props.append(h("p", { class: "muted" }, "Eine passende Regel genügt. Über Mitternacht geht auch (18:00 bis 07:00)."), rulesEditor(n));
        break;
      case "menu":
        props.append(select(n, "prompt", "Ansage („Für … drücken Sie 1“)", promptOptions(false)), keysEditor(n),
          number(n, "timeout", "Wartezeit auf Eingabe, Sekunden", 2, 20), number(n, "tries", "Versuche", 1, 5));
        break;
      case "tag":
        props.append(listInput(n, "tags", "Tags (Komma-getrennt)", RE_TAG, "nur a–z und 0–9, max. 5, z. B. unfall, vip"));
        break;
      case "condition":
        props.append(select(n, "kind", "Bedingung", Object.entries(D.conditions), false, () => {
          if (n.kind === "tag" && !n.tag) n.tag = "wichtig";
          if (n.kind === "caller_prefix" && !n.prefixes) n.prefixes = ["+49"];
          if (n.kind === "group_available" && !n.group && D.groups.length) n.group = D.groups[0].id;
          if (n.kind === "caller_list" && !n.list) n.list = D.lists.length ? D.lists[0].id : 0;
          render(); showProps();
        }));
        if (n.kind === "tag") props.append(listInputSingle(n));
        else if (n.kind === "caller_prefix") props.append(listInput(n, "prefixes", "Vorwahlen (Komma-getrennt)", RE_PREFIX, "z. B. +49171, +4930"));
        else if (n.kind === "group_available") props.append(select(n, "group", "Rufgruppe", groupOptions(), true));
        else if (n.kind === "caller_list") props.append(...listSelect(n));
        {
          const cb = h("input", { type: "checkbox", checked: !!n.negate });
          cb.addEventListener("change", () => { n.negate = cb.checked; markDirty(); render(); });
          props.append(h("label", { class: "check" }, cb, "Umkehren („nicht …“): „ja“, wenn die Bedingung NICHT zutrifft"));
        }
        break;
      case "switch":
        props.append(h("p", { class: "muted small" }, "Die erste zutreffende Regel bestimmt den Ausgang, sonst „sonst“."), rulesList(n));
        break;
      case "dial_out": {
        if (!D.destinations.length) props.append(h("p", { class: "flash warn" }, "Noch keine Ziele: erst unter Ablauf → Ziele nach draußen anlegen."));
        const cli = Object.entries(D.cliModes).concat(flow.dids.filter((d) => d.number.startsWith("+")).map((d) => ["did:" + d.id, "Eingangsnummer " + d.label + " (" + d.number + ")"]));
        props.append(select(n, "destination", "Ziel (nur bekannte Nummern)", D.destinations.map((d) => [d.id, d.name + " · " + d.number]), true),
          select(n, "cli", "Angezeigte Nummer beim Angerufenen", cli),
          number(n, "ring_time", "Klingeldauer, Sekunden", 10, 120),
          h("p", { class: "muted small" }, "Ausgang „Angerufener“ (gestrichelt): Was dort hängt, läuft beim Angerufenen, bevor beide verbunden werden, z. B. Ansage, Zusammenfassung oder „1 zum Annehmen“. Endet die Seite offen oder mit „Verbinden“, werden beide verbunden; „Ablehnen“ legt beim Angerufenen auf und der Anrufer geht über „nicht verbunden“ weiter. Der Anrufer hört solange Freizeichen."));
        break;
      }
      case "connect":
        props.append(h("p", { class: "muted" }, "Nur auf der Angerufenen-Seite: verbindet jetzt Anrufer und Angerufenen."));
        break;
      case "reject":
        props.append(h("p", { class: "muted" }, "Nur auf der Angerufenen-Seite: legt beim Angerufenen auf, der Anrufer geht am Ausgang „nicht verbunden“ weiter."));
        break;
      case "record":
        props.append(select(n, "mode", "Art", Object.entries(D.recordModes), false, () => { if (n.mode !== "message") { n.transcribe = false; n.notify = []; } render(); showProps(); }),
          select(n, "prompt", n.mode === "call" ? "Hinweis-Ansage (Pflicht: „Dieses Gespräch wird aufgezeichnet …“)" : "Ansage vor der Aufnahme (leer = sofort aufnehmen, z. B. für automatische Anrufe)", promptOptions(n.mode !== "call")));
        if (n.mode === "message") props.append(number(n, "max_seconds", "Höchstdauer, Sekunden (oder Ende per Taste)", 5, 600),
          number(n, "silence", "Ende nach so vielen Sekunden Stille (0 = bis Auflegen, Tasten beenden nicht)", 0, 30),
          notifyEditor(n));
        props.append(h("p", { class: "muted small" }, n.mode === "call"
          ? "Zeichnet das spätere Gespräch mit dem Agenten auf (nur solange verbunden). Gesprächsaufzeichnung braucht die Einwilligung aller Beteiligten (§ 201 StGB, DSGVO), auch der Mitarbeiter."
          : "Die Aufnahme erscheint beim Anruf unter „Aufnahmen“. Danach geht es am Ausgang weiter."));
        break;
      case "ai_say":
        props.append(area(n, "text", "Text, der gesprochen wird", 600, 4),
          h("p", { class: "muted small" }, "Die KI-Sprachausgabe (AI_TTS_* in ai.env) spricht den Text live. Gleiche Texte werden zwischengespeichert. Fällt sie aus, geht es ohne Ansage weiter. Für Ansagen, die sich nie ändern, ist eine Ansage-Datei besser (unter Ansagen auch per Text erzeugbar)."));
        break;
      case "ai_intake":
        props.append(area(n, "intro", "Begrüßung (nach dem KI-Hinweis)", 600),
          keyedList(n, "fields", "question", "Abzufragende Angaben", "Frage"),
          listInput(n, "tags", "Erlaubte Tags", RE_TAG, "Die KI darf nur diese Tags setzen."),
          number(n, "max_turns", "Gesprächsrunden", 2, 20));
        break;
      case "ai_route":
        props.append(area(n, "question", "Frage an den Anrufer (nach dem KI-Hinweis)", 600),
          keyedList(n, "categories", "description", "Kategorien (je Kategorie ein Ausgang)", "Beschreibung", true),
          listInput(n, "tags", "Erlaubte Tags", RE_TAG, "Die KI darf nur diese Tags setzen."));
        break;
      case "ai_agent":
        props.append(area(n, "intro", "Begrüßung (nach dem KI-Hinweis)", 600),
          area(n, "instructions", "Anweisungen an die KI", 4000, 8),
          listInput(n, "tags", "Erlaubte Tags", RE_TAG, "Die KI darf nur diese Tags setzen."),
          number(n, "max_turns", "Gesprächsrunden", 2, 30), number(n, "max_seconds", "Höchstdauer, Sekunden", 30, 900),
          h("p", { class: "muted small" }, "Feste Regeln gelten immer: keine Preise/Zeiten zusagen, bei Gefahr 112, auf Wunsch Mensch."));
        break;
      case "voicemail":
        props.append(select(n, "prompt", "Ansage vor der Aufnahme", promptOptions(true)));
        break;
      default:
        props.append(h("p", { class: "muted" }, "Beendet den Anruf."));
    }
    props.append(h("hr"), h("button", { type: "button", class: "danger", onclick: () => {
      if (window.confirm(`Knoten „${n.label}“ löschen?`)) deleteNode(n.id);
    } }, "Knoten löschen"));
  }
  // Regeln der Weiche: je Regel ein Ausgang; Ausgänge wandern beim Löschen mit
  // Nach dem Anruf transkribieren und an Empfänger aus der festen Liste schicken
  function notifyEditor(n) {
    const box = h("div", { class: "notify-box" });
    const tr = h("input", { type: "checkbox", checked: !!n.transcribe });
    tr.addEventListener("change", () => {
      n.transcribe = tr.checked;
      if (!tr.checked) n.notify = [];
      markDirty(); render(); showProps();
    });
    box.append(h("label", { class: "check" }, tr, "Nach dem Anruf transkribieren und zusammenfassen (KI)"));
    if (!n.transcribe) return box;
    n.notify = Array.isArray(n.notify) ? n.notify : [];
    if (!D.recipients.length) box.append(h("p", { class: "flash warn" }, "Noch keine Empfänger: unter Ablauf → Empfänger anlegen."));
    for (const r of D.recipients) {
      const cb = h("input", { type: "checkbox", checked: n.notify.includes(r.id) });
      cb.addEventListener("change", () => {
        n.notify = n.notify.filter((x) => x !== r.id);
        if (cb.checked) n.notify.push(r.id);
        markDirty(); render();
      });
      box.append(h("label", { class: "check" }, cb, `${r.kind}: ${r.name} (${r.address})`));
    }
    const at = h("input", { type: "checkbox", checked: n.attach !== false });
    at.addEventListener("change", () => { n.attach = at.checked; markDirty(); });
    box.append(h("label", { class: "check" }, at, "Aufnahme als MP3 an E-Mails anhängen"),
      h("p", { class: "muted small" }, "SMS enthalten Anrufer, Uhrzeit und Zusammenfassung, E-Mails zusätzlich das ganze Transkript. Versand erst, wenn die Aufnahme beendet ist."));
    return h("div", { class: "pfield" }, h("span", {}, "Transkript senden"), box);
  }

  function rulesList(n) {
    const box = h("div", { class: "rules" });
    n.rules.forEach((r, idx) => {
      const row = h("div", { class: "rule" });
      const name = h("input", { value: r.label, maxlength: 30, "aria-label": "Name der Regel" });
      name.addEventListener("input", () => { r.label = name.value; markDirty(); render(); });
      const kind = h("select", { "aria-label": "Art" });
      for (const [v, l] of Object.entries(D.conditions)) {
        const o = h("option", { value: v }, l);
        if (r.kind === v) o.selected = true;
        kind.append(o);
      }
      kind.addEventListener("change", () => {
        r.kind = kind.value;
        delete r.tag; delete r.prefixes; delete r.group; delete r.list;
        if (r.kind === "tag") r.tag = "wichtig";
        if (r.kind === "caller_prefix") r.prefixes = ["+49"];
        if (r.kind === "group_available") r.group = D.groups.length ? D.groups[0].id : 0;
        if (r.kind === "caller_list") r.list = D.lists.length ? D.lists[0].id : 0;
        markDirty(); render(); showProps();
      });
      row.append(field("Name", name), field("Art", kind));
      if (r.kind === "tag") row.append(listInputSingle(r));
      else if (r.kind === "caller_prefix") row.append(listInput(r, "prefixes", "Vorwahlen (Komma-getrennt)", RE_PREFIX, "z. B. +49171, +4930"));
      else if (r.kind === "group_available") row.append(select(r, "group", "Rufgruppe", groupOptions(), true));
      else if (r.kind === "caller_list") row.append(...listSelect(r));
      const neg = h("input", { type: "checkbox", checked: !!r.negate });
      neg.addEventListener("change", () => { r.negate = neg.checked; markDirty(); render(); });
      row.append(h("label", { class: "check" }, neg, "umkehren („nicht …“)"));
      row.append(h("button", { type: "button", class: "danger", onclick: () => {
        const old = n.out || {};
        n.rules.splice(idx, 1);
        const out = { else: old.else || "" };
        n.rules.forEach((_, j) => { out["r" + (j + 1)] = old["r" + (j < idx ? j + 1 : j + 2)] || ""; });
        n.out = out;
        markDirty(); render(); showProps();
      } }, "Regel entfernen"));
      box.append(row);
    });
    if (n.rules.length < 12) box.append(h("button", { type: "button", onclick: () => {
      n.rules.push({ label: "Regel " + (n.rules.length + 1), kind: "anonymous", negate: false });
      n.out = n.out || {};
      n.out["r" + n.rules.length] = "";
      markDirty(); render(); showProps();
    } }, "+ Regel"));
    return box;
  }
  function area(n, key, label, max, rows = 3) {
    const t = h("textarea", { rows, maxlength: max });
    t.value = n[key] || "";
    t.addEventListener("input", () => { n[key] = t.value; markDirty(); render(); });
    return field(label, t);
  }
  // Liste aus Kurzname + Text (Felder der KI-Aufnahme, Kategorien der KI-Entscheidung)
  function keyedList(n, key, textKey, label, textLabel, ports = false) {
    const box = h("div", { class: "kv-rows" });
    const syncOut = () => {
      if (!ports) return;
      const old = n.out || {};
      const out = {};
      for (const c of n[key]) out["cat:" + c.key] = old["cat:" + c.key] || "";
      out.unclear = old.unclear || "";
      n.out = out;
    };
    (n[key] || []).forEach((item, idx) => {
      const k = h("input", { value: item.key, maxlength: 24, "aria-label": "Kurzname" });
      const d = h("input", { value: item[textKey], maxlength: 300, "aria-label": textLabel });
      k.addEventListener("change", () => {
        const v = k.value.trim().toLowerCase();
        if (!RE_TAG.test(v) || n[key].some((x, j) => j !== idx && x.key === v)) { k.value = item.key; return; }
        if (ports && n.out) { n.out["cat:" + v] = n.out["cat:" + item.key] || ""; delete n.out["cat:" + item.key]; }
        item.key = v; syncOut(); markDirty(); render();
      });
      d.addEventListener("input", () => { item[textKey] = d.value; markDirty(); });
      const del = h("button", { type: "button", class: "danger", "aria-label": "entfernen", onclick: () => {
        n[key].splice(idx, 1); syncOut(); markDirty(); render(); showProps();
      } }, "×");
      box.append(h("div", { class: "kvrow" }, k, d, del));
    });
    box.append(h("button", { type: "button", onclick: () => {
      let i = n[key].length + 1;
      while (n[key].some((x) => x.key === "neu" + i)) i++;
      n[key].push({ key: "neu" + i, [textKey]: "" });
      syncOut(); markDirty(); render(); showProps();
    } }, "+ hinzufügen"));
    return field(label + " · Kurzname (a–z, 0–9) und " + textLabel, box);
  }
  function listInputSingle(n) {
    const i = h("input", { value: n.tag || "", maxlength: 24 });
    const warn = h("small", { class: "status-err" });
    i.addEventListener("input", () => {
      const v = i.value.trim();
      warn.textContent = RE_TAG.test(v) ? "" : "nur a–z und 0–9";
      if (RE_TAG.test(v)) { n.tag = v; markDirty(); render(); }
    });
    const f = field("Tag", i);
    f.append(warn);
    return f;
  }

  // ------------------------------------------------------------ Speichern / Deploy
  async function save() {
    setStatus("Speichere …", "");
    let res;
    try {
      const r = await fetch("/flow/save", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json", "X-CSRF-Token": CSRF },
        body: JSON.stringify({ flow }),
      });
      res = await r.json().catch(() => ({ ok: false, error: "Fehler " + r.status }));
    } catch (e) {
      res = { ok: false, error: "Keine Verbindung" };
    }
    if (res.ok) {
      dirty = false;
      setStatus(res.dirty ? "Gespeichert. Noch nicht live: „Deploy“ drücken." : "Gespeichert, entspricht Live.", "ok");
    } else {
      setStatus("Nicht gespeichert: " + res.error, "err");
    }
    return res.ok;
  }
  document.getElementById("ed-save").addEventListener("click", save);
  const publishForm = document.getElementById("ed-publish");
  publishForm.addEventListener("submit", async (ev) => {
    if (!dirty) return; // normaler Ablauf mit Rückfrage
    ev.preventDefault();
    ev.stopPropagation();
    if (!window.confirm("Änderungen speichern und live schalten (Deploy)?")) return;
    if (await save()) publishForm.submit();
  });
  window.addEventListener("beforeunload", (ev) => { if (dirty) { ev.preventDefault(); ev.returnValue = ""; } });

  function fitView() {
    const ids = [ENTRY].concat(flow.dids.map((d) => d.id), flow.nodes.map((n) => n.id));
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    for (const id of ids) {
      const g = geom(id);
      x0 = Math.min(x0, g.x); y0 = Math.min(y0, g.y);
      x1 = Math.max(x1, g.x + g.w + 90); y1 = Math.max(y1, g.y + g.h);
    }
    const r = svg.getBoundingClientRect();
    const k = Math.min(1.2, Math.max(0.3, Math.min((r.width - 40) / (x1 - x0), (r.height - 40) / (y1 - y0))));
    view.k = k;
    view.x = 20 - x0 * k;
    view.y = 20 - y0 * k;
    render();
  }
  document.getElementById("ed-fit").addEventListener("click", fitView);

  render();
  fitView();
  showProps();
})();
