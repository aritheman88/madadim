"""The citation network of the law book, for madadim.net/laws/network/.

    python network.py        communities + layout -> ../../laws/network/data.json (~1 min)

Nodes are laws with at least one reference to or from another law; an edge joins two laws when one
cites the other (weight = number of references, both directions summed for layout and communities;
the direction is kept in the output). Communities: Louvain (seeded, so reruns give the same groups),
each named after its two most-cited members. Layout: grouped_layout() below. A single ForceAtlas2
layout (plain or LinLog) was tried first: it draws the whole book as one dense core.
"""
import json
import os
import re
import sqlite3

import networkx as nx

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "data", "laws.db")
OUT = os.path.normpath(os.path.join(HERE, "..", "..", "laws", "network", "data.json"))
KIND = {"basic": 0, "law": 0, "ordinance": 0,               # primary legislation
        "regulation": 1, "order": 1, "rules": 1,            # secondary legislation
        "notice": 2, "proclamation": 2, "treaty": 2, "other": 2}


def short(t):
    t = re.sub(r"\s*\[[^\]]*\]", "", t)
    return re.sub(r",?\s*(ה?תש|תר)[^,]*$", "", t).strip()


def grouped_layout(G, comms, comm_of):
    """Two levels, so communities stay apart and readable (a single force layout of this graph is one
    dense core): (1) place communities by a force layout of the community graph (edge weight = links
    between them), then push circles apart until none overlap; (2) lay out each community's own
    subgraph inside its circle, area proportional to its size. Seconds, deterministic."""
    import math
    import numpy as np
    k = len(comms)
    radius = [math.sqrt(len(c)) for c in comms]
    CG = nx.Graph()
    CG.add_nodes_from(range(k))
    for a, b, d in G.edges(data=True):
        ca, cb = comm_of[a], comm_of[b]
        if ca != cb:
            w = CG[ca][cb]["weight"] + d["weight"] if CG.has_edge(ca, cb) else d["weight"]
            CG.add_edge(ca, cb, weight=w)
    for a, b, d in CG.edges(data=True):  # normalize by size, so big communities don't attract everything
        d["w"] = d["weight"] / math.sqrt(len(comms[a]) * len(comms[b]))
    cpos = nx.spring_layout(CG, weight="w", seed=3, iterations=500, k=1.2)
    centers = np.array([cpos[i] for i in range(k)]) * 60
    r = np.array(radius) * 1.15 + 2
    for _ in range(2000):  # resolve overlaps, nudging toward the middle so gaps stay small
        moved = False
        for i in range(k):
            for j in range(i + 1, k):
                d = centers[j] - centers[i]
                dist = math.hypot(*d) or 1e-6
                overlap = r[i] + r[j] + 1.5 - dist
                if overlap > 0:
                    push = d / dist * overlap / 2
                    centers[i] -= push
                    centers[j] += push
                    moved = True
        centers *= 0.995 if moved else 0.999
        if not moved and _ > 200:
            break
    pos = {}
    for i, c in enumerate(comms):
        sub = G.subgraph(c)
        if len(c) == 1:
            local = {next(iter(c)): np.zeros(2)}
        else:
            H = nx.Graph()
            H.add_nodes_from(sub.nodes)
            for a, b, d in sub.edges(data=True):
                H.add_edge(a, b, w=1 + d["weight"] ** 0.5)
            local = nx.spring_layout(H, weight="w", seed=5, iterations=200, k=1.6 / math.sqrt(len(c)))
        pts = np.array(list(local.values()), dtype=float)
        pts -= pts.mean(axis=0)
        scale = np.percentile(np.hypot(pts[:, 0], pts[:, 1]), 95) or 1
        for n, p in local.items():
            q = (np.asarray(p) - pts.mean(axis=0) * 0) / scale * radius[i]
            if math.hypot(*q) > radius[i] * 1.1:  # keep stragglers inside the circle
                q = q / math.hypot(*q) * radius[i] * 1.1
            pos[n] = (centers[i] + q).tolist()
    return pos


def main():
    db = sqlite3.connect(DB)
    pairs = db.execute("SELECT from_pageid, to_pageid, COUNT(*) FROM ref WHERE to_pageid IS NOT NULL "
                       "AND to_pageid <> from_pageid GROUP BY 1, 2").fetchall()
    G = nx.Graph()
    for a, b, w in pairs:
        if G.has_edge(a, b):
            G[a][b]["weight"] += w
        else:
            G.add_edge(a, b, weight=w)
    law = {r[0]: r[1:] for r in db.execute("SELECT pageid, title, kind, year, cited_by, cites FROM law")}

    comms = sorted(nx.community.louvain_communities(G, weight="weight", seed=1), key=len, reverse=True)
    comm_of = {n: i for i, c in enumerate(comms) for n in c}
    pos = grouped_layout(G, comms, comm_of)

    # normalize coordinates to [0, 1000] around the median, clipping far outliers
    xs = sorted(p[0] for p in pos.values())
    ys = sorted(p[1] for p in pos.values())
    lo_x, hi_x = xs[len(xs) // 200], xs[-len(xs) // 200 - 1]
    lo_y, hi_y = ys[len(ys) // 200], ys[-len(ys) // 200 - 1]
    span = max(hi_x - lo_x, hi_y - lo_y)

    def norm(p):
        x = (p[0] - (lo_x + hi_x) / 2) / span * 1000
        y = (p[1] - (lo_y + hi_y) / 2) / span * 1000
        return round(max(-650, min(650, x)), 1), round(max(-650, min(650, y)), 1)

    nodes = sorted(G.nodes, key=lambda n: -law[n][3])  # biggest first; drawn last-to-first
    index = {n: i for i, n in enumerate(nodes)}
    out_nodes = []
    for n in nodes:
        title, kind, year, cited_by, cites = law[n]
        x, y = norm(pos[n])
        out_nodes.append([n, title, x, y, cited_by, cites, KIND.get(kind, 2), comm_of[n], year or 0])
    out_edges = [[index[a], index[b], w] for a, b, w in pairs]
    out_comms = []
    for i, c in enumerate(comms):
        top = sorted(c, key=lambda n: -law[n][3])[:5]
        cx = sum(norm(pos[n])[0] for n in c) / len(c)
        cy = sum(norm(pos[n])[1] for n in c) / len(c)
        out_comms.append({"id": i, "size": len(c), "label": " · ".join(short(law[n][0]) for n in top[:2]),
                          "top": top, "x": round(cx, 1), "y": round(cy, 1)})
    meta = {k: json.loads(v) for k, v in db.execute("SELECT key, value FROM meta WHERE key IN ('dump','built')")}
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump({"meta": {**meta, "nodes": len(out_nodes), "edges": len(out_edges), "communities": len(comms)},
                   "nodes": out_nodes, "edges": out_edges, "communities": out_comms},
                  f, ensure_ascii=False, separators=(",", ":"))
    print(f"network: {len(out_nodes)} nodes, {len(out_edges)} edges, {len(comms)} communities -> {OUT} "
          f"({os.path.getsize(OUT) / 2**20:.1f} MB)")
    for c in out_comms[:12]:
        print(f"  {c['id']:2} {c['size']:4}  {c['label']}")


if __name__ == "__main__":
    main()
