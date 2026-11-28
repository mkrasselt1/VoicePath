"""
Geometrie des Anrufablaufs: Positionen, Ports, Verbindungen.
Dieselben Maße benutzt der Browser-Editor (static/editor.js), damit die
Anrufweg-Ansicht genauso aussieht wie der Editor.
"""
from . import vpschema as S

NODE_W = 210
PORT_GAP = 28
ENTRY_W, ENTRY_H = 170, 56


def node_h(n_ports):
    return max(64, 24 + PORT_GAP * n_ports)


def port_y(y, h, i, n):
    return y + h / 2 + (i - (n - 1) / 2) * PORT_GAP


def ensure_positions(flow):
    """Ältere Abläufe ohne Positionen automatisch anordnen (Spalten nach Breitensuche)."""
    nodes = flow.get("nodes", [])
    if nodes and all(n.get("x") or n.get("y") for n in nodes):
        flow.setdefault("entry_xy", [40, 40])
        return flow
    by_id = {n["id"]: n for n in nodes}
    layer, order = {}, []
    entry = flow.get("entry", "")
    if entry in by_id:
        layer[entry] = 0
        queue = [entry]
        while queue:
            cur = queue.pop(0)
            order.append(cur)
            for tgt, _ in S.node_targets(by_id[cur]):
                if tgt in by_id and tgt not in layer:
                    layer[tgt] = layer[cur] + 1
                    queue.append(tgt)
    last = max(layer.values(), default=-1)
    for i in by_id:
        if i not in layer:
            layer[i] = last + 1
            order.append(i)
    rows = {}
    for i in order:
        col = layer[i]
        row = rows.get(col, 0)
        rows[col] = row + 1
        by_id[i]["x"] = 40 + (col + 1) * (NODE_W + 90)
        by_id[i]["y"] = 40 + row * 110
    flow["entry_xy"] = [40, 40]
    return flow


def _summary(n, groups, prompts, lists=None):
    lists = lists or {}
    t = n["type"]
    if t == "announcement":
        return prompts.get(n.get("prompt", ""), n.get("prompt", ""))
    if t == "ringgroup":
        return f"{groups.get(n.get('group'), '?')} · {n.get('ring_time', 30)} s × {n.get('rounds', 1)}"
    if t == "timecheck":
        rules = n.get("rules", [])
        if not rules:
            return "keine Regeln"
        r = rules[0]
        d = r["days"]
        days = f"{S.DAY_LABELS[d[0]]}–{S.DAY_LABELS[d[-1]]}" if len(d) > 1 else S.DAY_LABELS[d[0]]
        return f"{days} {r['from']}–{r['to']}" + (f" (+{len(rules) - 1})" if len(rules) > 1 else "")
    if t == "menu":
        return "Tasten " + (", ".join(sorted(n.get("options", {}))) or "–")
    if t == "tag":
        return ", ".join("#" + x for x in n.get("tags", []))
    if t == "condition":
        k, neg = n.get("kind"), "nicht " if n.get("negate") else ""
        if k == "tag":
            return f"{neg}hat #{n.get('tag', '')}" if not neg else f"hat #{n.get('tag', '')} nicht"
        if k == "caller_prefix":
            return f"Nummer {neg}" + ", ".join(n.get("prefixes", []))
        if k == "anonymous":
            return f"Anrufer {neg}anonym"
        if k == "caller_list":
            return f"{neg}auf Liste {lists.get(n.get('list'), '?')}"
        return f"{groups.get(n.get('group'), '?')} {neg}besetzt?"
    if t == "switch":
        return " · ".join(r.get("label", "") for r in n.get("rules", []))
    if t == "dial_out":
        return {"caller": "zeigt Anrufer", "own": "zeigt Hauptnummer"}.get(n.get("cli"), "zeigt Eingangsnummer")
    if t == "connect":
        return "Beide verbinden"
    if t == "reject":
        return "Angerufener legt auf"
    if t == "record":
        if n.get("mode") == "call":
            return "Gespräch mitschneiden"
        return f"Nachricht{'' if n.get('prompt') else ' sofort'}, max. {n.get('max_seconds', 60)} s"
    if t == "ai_say":
        return "„" + n.get("text", "") + "“"
    if t == "ai_intake":
        return "Felder: " + ", ".join(f["key"] for f in n.get("fields", []))
    if t == "ai_route":
        return "→ " + ", ".join(c["key"] for c in n.get("categories", []))
    if t == "ai_agent":
        return f"max. {n.get('max_turns', 12)} Runden"
    if t == "voicemail":
        return "Box 100"
    return ""


def _short(text, n=28):
    return text if len(text) <= n else text[: n - 1] + "…"


def _wire(px, py, tx, ty):
    dx = max(50, abs(tx - px) / 2)
    return f"M{px:.0f},{py:.0f} C{px + dx:.0f},{py:.0f} {tx - dx:.0f},{ty:.0f} {tx:.0f},{ty:.0f}"


def layout(flow, groups=None, prompts=None, visited=None, taken=None, lists=None):
    groups, prompts = groups or {}, prompts or {}
    visited, taken = visited or set(), taken or set()
    flow = ensure_positions({**flow, "nodes": [dict(n) for n in flow.get("nodes", [])]})
    nodes = flow["nodes"]
    geo = {}
    out_nodes, edges, ends = [], [], []

    ex, ey = flow["entry_xy"]
    geo["entry"] = (ex, ey, ENTRY_W, ENTRY_H)
    dids = flow.get("dids", [])
    out_nodes.append({"id": "entry", "x": ex, "y": ey, "w": ENTRY_W, "h": ENTRY_H, "type": "entry",
                      "type_label": "Eingang", "title": "Alle anderen Nummern" if dids else "Anruf kommt an",
                      "summary": "", "visited": "entry" in visited, "ports": [], "link": None})
    for d in dids:
        geo[d["id"]] = (d["x"], d["y"], ENTRY_W, ENTRY_H)
        out_nodes.append({"id": d["id"], "x": d["x"], "y": d["y"], "w": ENTRY_W, "h": ENTRY_H, "type": "entry",
                          "type_label": "Eingang " + _short(d["number"], 18), "title": _short(d["label"], 20),
                          "summary": "", "visited": d["id"] in visited, "ports": [], "link": None})
    _, callee = S.flow_lanes(flow)
    for n in nodes:
        ports = S.node_ports(n)
        h = node_h(len(ports))
        geo[n["id"]] = (n["x"], n["y"], NODE_W, h)
        out_nodes.append({
            "id": n["id"], "x": n["x"], "y": n["y"], "w": NODE_W, "h": h,
            "type": n["type"] + (" lane-callee" if n["id"] in callee else ""),
            "type_label": S.NODE_TYPES.get(n["type"], n["type"]), "title": _short(n.get("label", n["id"])),
            "summary": _short(_summary(n, groups, prompts, lists), 32), "visited": n["id"] in visited,
            "ports": [{"y": port_y(n["y"], h, i, len(ports)), "label": lbl} for i, (_, lbl, _) in enumerate(ports)],
            "link": "/flow",
        })

    def connect(src, px, py, tgt, label, fb=False, lane=False):
        if tgt in geo:
            tx, ty, _, th = geo[tgt]
            edges.append({"d": _wire(px, py, tx, ty + th / 2), "taken": (src, tgt) in taken, "callee": lane,
                          "label": label, "lx": px + 10, "ly": py - 6})
        else:
            edges.append({"d": f"M{px:.0f},{py:.0f} L{px + 36:.0f},{py:.0f}", "taken": False, "end": True,
                          "label": label, "lx": px + 10, "ly": py - 6})
            ends.append({"x": px + 42, "y": py, "fallback": fb is True and not lane,
                         "text": "wie „alle anderen“" if fb == "default" else "verbinden" if lane
                         else "Mensch (Fallback)" if fb else "Ende"})

    connect("entry", ex + ENTRY_W, ey + ENTRY_H / 2, flow.get("entry", ""), "", S.open_to_fallback("entry", ""))
    for d in dids:
        connect(d["id"], d["x"] + ENTRY_W, d["y"] + ENTRY_H / 2, d["next"], "", "default")
    for n in nodes:
        ports = S.node_ports(n)
        x, y, w, h = geo[n["id"]]
        for i, (key, label, tgt) in enumerate(ports):
            lane = n["id"] in callee or (n["type"] == "dial_out" and key == "callee")
            connect(n["id"], x + w, port_y(y, h, i, len(ports)), tgt, label, S.open_to_fallback(n["type"], key),
                    lane)

    xs = [g[0] + g[2] for g in geo.values()]
    ys = [g[1] + g[3] for g in geo.values()]
    return {"nodes": out_nodes, "edges": edges, "ends": ends,
            "width": int(max(xs) + 160), "height": int(max(ys) + 60)}


def path_edges(path, entry="entry"):
    taken = set()
    if path:
        taken.add((entry or "entry", path[0]))
    for a, b in zip(path, path[1:]):
        taken.add((a, b))
    return taken
