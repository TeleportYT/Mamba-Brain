"""Integrations: every system The Watcher can read, built in or added by config.

Built-in integrations (ACI, NDO, Avi, Grafana) are Python connectors. Any other system can be added with a
YAML file (see app/integrations/rest.py) and no code. A site that doesn't run a built-in product turns it off
with MAMBA_INTEGRATIONS_DISABLED (e.g. "avi,grafana"), so The Watcher never offers tools for systems that
aren't there and its prompt only names what it can actually read.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache

from app.config import get_settings
from app.integrations.rest import RestSpec, load_dir


@dataclass
class Integration:
    name: str
    title: str
    kind: str  # what sort of system, in plain words
    tools: list[str] = field(default_factory=list)
    builtin: bool = True
    configured: Callable[[], bool] = lambda: True
    spec: RestSpec | None = None

    @property
    def enabled(self) -> bool:
        return self.name not in disabled() and self.configured()


def disabled() -> set[str]:
    return {x.strip().lower() for x in get_settings().integrations_disabled.split(",") if x.strip()}


def _ndo_configured() -> bool:
    from app.connectors import ndo

    return ndo.configured()


def _aci_title() -> str:
    from app.connectors.aci_apic import configured_sites

    sites = [n for n, _ in configured_sites()]
    return (f"Cisco ACI ({len(sites)} site(s): {', '.join(sites)}, each its own APIC cluster)"
            if sites else "Cisco ACI")


CORE_TOOLS = ["search_team_docs", "team_files", "read_team_file", "critical_alerts_panel",
              "correlated_incidents", "audit_findings", "propose_learning", "proactive_insights", "follow_procedure",
              "seen_before", "draft_incident_review", "review_change", "knowledge_gaps",
              "network_map"]

BUILTIN = [
    Integration("aci", "Cisco ACI", "data-center network fabric (APIC)",
                ["aci_fabric_inventory", "aci_faults", "aci_tenants_epgs_bds", "aci_contracts",
                 "aci_recent_changes", "aci_find_endpoint", "aci_fabric_edge"]),
    Integration("vmware", "VMware vCenter (via ACI VMM)", "VMs, ESXi hosts and port groups as APIC sees them",
                ["aci_vmm"]),
    Integration("ndo", "Cisco NDO", "multi-site network orchestration", ["ndo_orchestration"],
                configured=_ndo_configured),
    Integration("avi", "VMware Avi / NSX ALB", "application load balancing",
                ["avi_virtual_services", "avi_pools", "avi_certificates"]),
    Integration("grafana", "Grafana", "observability and alerting", ["grafana_alerts"]),
]


@lru_cache
def rest_specs() -> tuple[tuple[RestSpec, ...], tuple[str, ...]]:
    specs, errors = load_dir()
    sim = get_settings().integrations_sim.strip()
    if sim:
        from app.integrations.rest import sim_specs

        taken = {s.name for s in specs}
        specs += [s for s in sim_specs(sim) if s.name not in taken]  # a real file always wins
    return tuple(specs), tuple(errors)


def reload() -> None:
    from app import skills
    from app.integrations import mcp_servers

    rest_specs.cache_clear()
    mcp_servers.reload()
    skills.reload()


def all_integrations() -> list[Integration]:
    out = list(BUILTIN)
    for spec in rest_specs()[0]:
        out.append(Integration(spec.name, spec.title, spec.description or "read-only REST API",
                               [spec.tool_name(e) for e in spec.endpoints], builtin=False, spec=spec))
    from app.integrations import mcp_servers

    for m in mcp_servers.specs()[0]:
        out.append(Integration(m.integration, m.title, m.description or "MCP server",
                               mcp_servers.tool_names_for(m.name), builtin=False))
    return out


def enabled() -> list[Integration]:
    return [i for i in all_integrations() if i.enabled]


def enabled_tool_names() -> set[str]:
    names = set(CORE_TOOLS)
    for i in enabled():
        names.update(i.tools)
    return names


def rest_spec_for_tool(tool: str) -> tuple[RestSpec, object] | None:
    for spec in rest_specs()[0]:
        if spec.name in disabled():
            continue
        for ep in spec.endpoints:
            if spec.tool_name(ep) == tool:
                return spec, ep
    return None


def describe() -> str:
    """One line for the prompt: the systems this deployment can read right now."""
    parts = []
    for i in enabled():
        if i.name.startswith("mcp_") and not i.tools:
            continue  # an MCP server that isn't reachable (or offers nothing allowed) can't be read
        title = _aci_title() if i.name == "aci" else i.title
        parts.append(f"{title} [{i.kind}]")
    parts.append("the team's indexed documents and approved knowledge")
    return "; ".join(parts) + "."


def status() -> dict:
    from app import skills
    from app.integrations import mcp_servers

    specs, errors = rest_specs()
    errors = (*errors, *mcp_servers.specs()[1])
    return {"mcp_servers": mcp_servers.server_status(), "skills": skills.status(),
            "integrations": [{"name": i.name, "title": i.title, "kind": i.kind, "builtin": i.builtin,
                              "enabled": i.enabled, "disabled_by_config": i.name in disabled(),
                              "tools": i.tools} for i in all_integrations()],
            "core_tools": CORE_TOOLS, "config_errors": list(errors),
            "integrations_dir": get_settings().integrations_dir}
