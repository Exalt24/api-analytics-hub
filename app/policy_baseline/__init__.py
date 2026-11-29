"""Policy as code for Microsoft Entra Conditional Access, Intune compliance and Defender for Endpoint: read the policies, compare them with a baseline file, report drift per tenant.

Read only, written from Microsoft's public documentation (docs/vendor-contract/graph-policy/) and tested against a stand-in Graph server, never a live tenant. See docs/msp.md.
"""
from .baseline import Baseline, BaselineError, Finding, evaluate, load_baseline, parse_baseline
from .graph import GraphBroken, GraphNotFound, GraphPolicyClient, GraphRefused
from .report import TenantResult, check_tenants, render_json, render_table

__all__ = ["Baseline", "BaselineError", "Finding", "evaluate", "load_baseline", "parse_baseline", "GraphBroken", "GraphNotFound", "GraphPolicyClient", "GraphRefused", "TenantResult", "check_tenants",
           "render_json", "render_table"]
