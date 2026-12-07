import type { LineageEdge, LineageNode } from "@/lib/api/operations";

export const NODE_W = 210;
export const NODE_H = 64;
const GAP_X = 96;
const GAP_Y = 28;

/**
 * Deterministic layered layout for a lineage DAG: each node's column is the length of the
 * longest path reaching it (sources in column 0), rows follow creation time then label. Cycles
 * cannot occur in provenance, but a defensive iteration cap keeps a malformed graph finite.
 */
export function layout(nodes: LineageNode[], edges: LineageEdge[]): Map<string, { x: number; y: number }> {
  const ids = new Set(nodes.map((n) => n.id));
  const incoming = new Map<string, string[]>();
  for (const e of edges) {
    if (!ids.has(e.source) || !ids.has(e.target)) continue;
    incoming.set(e.target, [...(incoming.get(e.target) ?? []), e.source]);
  }
  const layer = new Map<string, number>(nodes.map((n) => [n.id, 0]));
  for (let pass = 0; pass < nodes.length + 1; pass++) {
    let changed = false;
    for (const n of nodes) {
      const best = Math.max(0, ...(incoming.get(n.id) ?? []).map((s) => (layer.get(s) ?? 0) + 1));
      if (best !== layer.get(n.id) && best <= nodes.length) {
        layer.set(n.id, best);
        changed = true;
      }
    }
    if (!changed) break;
  }
  const columns = new Map<number, LineageNode[]>();
  for (const n of nodes) {
    const l = layer.get(n.id) ?? 0;
    columns.set(l, [...(columns.get(l) ?? []), n]);
  }
  const out = new Map<string, { x: number; y: number }>();
  const tallest = Math.max(1, ...Array.from(columns.values()).map((c) => c.length));
  for (const [l, col] of columns) {
    col.sort((a, b) => (a.created_at ?? "").localeCompare(b.created_at ?? "") || a.label.localeCompare(b.label));
    const offset = ((tallest - col.length) * (NODE_H + GAP_Y)) / 2;
    col.forEach((n, i) => out.set(n.id, { x: l * (NODE_W + GAP_X), y: offset + i * (NODE_H + GAP_Y) }));
  }
  return out;
}

/** The API lineage kind and id to re-centre the graph on a node, or null if it cannot be. */
export function recenterTarget(node: LineageNode): { kind: string; id: string } | null {
  const [type, raw] = node.id.split(":", 2);
  if (node.status === "deleted") return null;
  if (type === "output" || type === "rejected") return { kind: "execution", id: raw };
  if (["dataset", "version", "execution", "schedule"].includes(type)) return { kind: type, id: raw };
  return null;
}

/** Every node connected to `id` through edges in either direction (its ancestors and descendants). */
export function dependencies(id: string, edges: LineageEdge[]): Set<string> {
  const out = new Set([id]);
  for (const forward of [true, false]) {
    const queue = [id];
    while (queue.length) {
      const cur = queue.shift() as string;
      for (const e of edges) {
        const [from, to] = forward ? [e.source, e.target] : [e.target, e.source];
        if (from === cur && !out.has(to)) {
          out.add(to);
          queue.push(to);
        }
      }
    }
  }
  return out;
}
