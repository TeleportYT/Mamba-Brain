import type { TopoKind, TopoRow } from "@/lib/api";

export const KINDS: TopoKind[] = ["site", "network", "vrf", "subnet"];
export const KIND: Record<TopoKind, { label: string; many: string; help: string }> = {
  site: { label: "Site", many: "sites", help: "A place: a data center or a branch" },
  network: { label: "Network", many: "networks", help: "A named network or environment, such as an ACI tenant" },
  vrf: { label: "VRF", many: "VRFs", help: "A routing table of its own" },
  subnet: { label: "Subnet", many: "subnets", help: "A VLAN, a bridge domain or an address range" },
};

/** Same rule as the server (engine/topology.py): sites outermost, subnets innermost, networks and VRFs either way round. */
export const canHold = (outer: TopoKind, inner: TopoKind) =>
  outer !== "subnet" && inner !== "site" && !(outer === "vrf" && inner === "vrf");

export const pathText = (r: Pick<TopoRow, "path">) => r.path.map((p) => p.name).join(" / ");

/** "On APIC, 2 documents": where The Watcher got it. */
export function sourceText(r: TopoRow) {
  if (r.origin === "team") return "Added by the team";
  if (!r.seen) return "No longer found";
  const docs = r.origin === "apic" ? r.evidence_count - 1 : r.evidence_count;
  const d = docs > 0 ? `${docs} ${docs === 1 ? "mention" : "mentions"} in documents` : "";
  return r.origin === "apic" ? (d ? `On APIC, ${d}` : "On APIC") : d;
}

export const input = "h-9 w-full rounded-md border border-edge bg-bg px-3 text-[13px] outline-none focus:border-accent";
