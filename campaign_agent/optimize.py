"""Decision engine: CompiledModel -> verified Plan.

Variables are integer-cent spend (divisible) or binaries (whole bookings). Objectives are solved
lexicographically (each achieved stage value is fixed before the next); no epsilon merging. LP (HiGHS) is
used first; if any spend variable lands off the cent grid, or binaries exist, the stages are re-solved as
MILP. Every released plan is re-verified exactly with Fractions in the submitted monetary unit.
"""
from __future__ import annotations

import dataclasses

from dataclasses import dataclass, field
from fractions import Fraction
from typing import Optional

import numpy as np
from scipy.optimize import Bounds, LinearConstraint, milp

from campaign_agent.metrics import F
from campaign_agent.spec import CompiledModel

TOL = 1e-7
STAGE_SLACK = 1e-6


@dataclass
class Plan:
    allocations: list[dict]                    # {ad_id, scope_id, amount: Fraction, var_id, kind}
    unallocated: Fraction
    stages: list[dict]
    binding: list[str]
    verification: list[dict]
    status: str                                # optimal | infeasible | uncertified | held | verification_failed
    solver: str
    assumptions: list[str] = field(default_factory=list)
    selected_options: list[dict] = field(default_factory=list)

    @property
    def total(self) -> Fraction:
        return sum((a["amount"] for a in self.allocations), Fraction(0))


def _stage_plan(model: CompiledModel) -> list[str]:
    if model.objective == "cost_per_outcome":
        return ["spend", "outcomes"] if model.ordering == "utilization_first" else ["ratio", "spend"]
    if model.objective == "max_confirmed_outcomes":
        return ["outcomes", "min_spend"]
    return ["net", "min_spend"]


def _obj_vector(model: CompiledModel, name: str, cents: bool) -> np.ndarray:
    """Coefficients per variable; divisible vars are in cents (or dollars), bookings binary."""
    s = Fraction(1, 100) if cents else Fraction(1)
    out = []
    for c in model.candidates:
        if name in ("spend", "min_spend"):
            v = (s if c.kind == "divisible" else c.ub_usd)
        elif name == "outcomes":
            v = c.outcomes_per_usd * s if c.kind == "divisible" else Fraction(c.booking_outcomes or 0)
        elif name == "net":
            v = (c.net_per_usd * s if c.net_per_usd is not None else Fraction(-10**6)) if c.kind == "divisible" \
                else (c.booking_net if c.booking_net is not None else Fraction(-10**9))
        else:
            raise ValueError(name)
        out.append(float(-v if name == "min_spend" else v))
    return np.array(out)


def _matrix(model: CompiledModel, cents: bool):
    idx = {c.var_id: i for i, c in enumerate(model.candidates)}
    A, lo, hi = [], [], []
    for r in model.rows:
        row = np.zeros(len(idx))
        for v, coef in r.coeffs.items():
            c = model.candidates[idx[v]]
            row[idx[v]] = float(coef / 100 if (cents and c.kind == "divisible") else coef)
        A.append(row)
        rhs = float(r.rhs)
        lo.append(-np.inf if r.op == "<=" else rhs)
        hi.append(np.inf if r.op == ">=" else rhs)
    return A, lo, hi


def _solve_stages(model: CompiledModel, integral: bool) -> tuple[Optional[np.ndarray], list[dict], str]:
    n = len(model.candidates)
    cents = True
    ub = np.array([float(c.ub_usd * 100) if (c.kind == "divisible" and c.ub_usd is not None) else
                   (float(model.budget * 100) if c.kind == "divisible" else 1.0) for c in model.candidates])
    integrality = np.array([1 if (integral or c.kind == "booking") else 0 for c in model.candidates])
    A, lo, hi = _matrix(model, cents)
    stages, x = [], None
    order = _stage_plan(model)
    ranked = sorted(range(n), key=lambda i: (-model.candidates[i].outcomes_per_usd, model.candidates[i].scope_id,
                                             model.candidates[i].ad_id, model.candidates[i].var_id))
    tie_breaks = [f"lex:{model.candidates[i].var_id}" for i in ranked]
    for name in order + tie_breaks:
        if name == "ratio":
            res = _dinkelbach(model, A, lo, hi, ub, integrality)
            if res is None:
                return None, stages + [{"stage": "ratio", "status": "infeasible_or_empty"}], "infeasible"
            rho, _ = res
            # fix pooled ratio: outcomes - rho*spend >= 0, and require positive spend
            out_v, sp_v = _obj_vector(model, "outcomes", True), _obj_vector(model, "spend", True)
            A.append(out_v - rho * sp_v); lo.append(-TOL); hi.append(np.inf)
            stages.append({"stage": "ratio", "outcomes_per_usd": rho, "status": "optimal"})
            continue
        if name.startswith("lex:"):
            c = np.zeros(n); c[[i for i in range(n) if model.candidates[i].var_id == name[4:]][0]] = 1.0
        else:
            c = _obj_vector(model, name, True)
        cons = [LinearConstraint(np.array(A), np.array(lo), np.array(hi))] if A else []
        r = milp(-c, constraints=cons, integrality=integrality, bounds=Bounds(np.zeros(n), ub),
                 options={"time_limit": 30, "mip_rel_gap": 0})
        if name.startswith("lex:") and (r.x is None or r.status != 0):
            stages.append({"stage": name, "status": "skipped", "why": r.message})  # tie-break only; keep previous x
            continue
        if r.x is None:
            return None, stages + [{"stage": name, "status": r.message}], "infeasible"
        val = float(c @ r.x)
        if not name.startswith("lex:"):
            stages.append({"stage": name, "status": "optimal" if r.status == 0 else r.message, "value": val,
                           "solver": "HiGHS-MILP" if integrality.any() else "HiGHS-LP"})
        status = "optimal" if r.status == 0 else ("uncertified" if r.status == 1 else "infeasible")
        if status != "optimal":
            return r.x, stages, status
        # fix the achieved stage value; slack absorbs HiGHS feasibility tolerance (exact recheck happens later)
        A.append(c); lo.append(val - STAGE_SLACK * max(1.0, abs(val))); hi.append(np.inf)
        x = r.x
    if n == 0:
        x = np.zeros(0)
    return x, stages, "optimal"


def _dinkelbach(model, A, lo, hi, ub, integrality, iters: int = 30):
    """Max pooled outcomes/spend over plans with spend >= $0.01 (linear-fractional)."""
    n = len(model.candidates)
    if n == 0:
        return None
    out_v, sp_v = _obj_vector(model, "outcomes", True), _obj_vector(model, "spend", True)
    A2, lo2, hi2 = A + [sp_v], lo + [0.01], hi + [np.inf]
    rho, x = 0.0, None
    for _ in range(iters):
        r = milp(-(out_v - rho * sp_v), constraints=[LinearConstraint(np.array(A2), np.array(lo2), np.array(hi2))],
                 integrality=integrality, bounds=Bounds(np.zeros(n), ub), options={"time_limit": 30})
        if r.x is None:
            return None
        x = r.x
        new = float(out_v @ x) / float(sp_v @ x)
        if abs(new - rho) <= 1e-12:
            break
        rho = new
    return rho, x


def _to_exact(model: CompiledModel, x: np.ndarray) -> dict[str, Fraction]:
    vals = {}
    for c, v in zip(model.candidates, x):
        if c.kind == "booking":
            vals[c.var_id] = Fraction(int(round(v)))
        else:
            vals[c.var_id] = Fraction(int(round(v)), 100)
    return vals


def verify(model: CompiledModel, vals: dict[str, Fraction]) -> list[dict]:
    """Exact feasibility check of a plan (dollars for divisible vars, 0/1 for bookings)."""
    out = []
    for c in model.candidates:
        v = vals.get(c.var_id, Fraction(0))
        ok = (v in (0, 1)) if c.kind == "booking" else (v >= 0 and (v * 100).denominator == 1 and (c.ub_usd is None or v <= c.ub_usd))
        if not ok:
            out.append({"check": f"bounds:{c.var_id}", "ok": False, "value": str(v)})
    for r in model.rows:
        lhs = sum((coef * vals.get(v, Fraction(0)) for v, coef in r.coeffs.items()), Fraction(0))
        ok = lhs <= r.rhs if r.op == "<=" else (lhs >= r.rhs if r.op == ">=" else lhs == r.rhs)
        out.append({"check": r.row_id, "ok": ok, "lhs": str(lhs), "op": r.op, "rhs": str(r.rhs), "binding": lhs == r.rhs})
    return out


def solve(model: CompiledModel) -> Plan:
    if not model.candidates:
        return Plan([], model.budget, [{"stage": "none", "status": "no_fundable_candidates"}], [],
                    [], "held" if model.hold_all else "optimal", "none", model.assumptions)
    integral = any(c.kind == "booking" for c in model.candidates)
    x, stages, status = _solve_stages(model, integral)
    solver = "HiGHS-MILP" if integral else "HiGHS-LP"
    if x is not None and status == "optimal" and not integral:
        if any(abs(v - round(v)) > 1e-6 for v in x):   # off the cent grid -> integral re-solve
            x, stages, status = _solve_stages(model, True)
            solver = "HiGHS-MILP(cent-grid)"
    if x is None:
        return Plan([], model.budget, stages, [], [], status, solver, model.assumptions)
    vals = _to_exact(model, x)
    checks = verify(model, vals)
    if not all(c["ok"] for c in checks):
        return Plan([], model.budget, stages, [], checks, "verification_failed", solver, model.assumptions)
    merged: dict[tuple[str, str], dict] = {}
    selected_options = []
    for c in model.candidates:
        v = vals[c.var_id]
        if v <= 0:
            continue
        if c.kind == "booking":
            selected_options.append({"option_id": c.option_id, "var_id": c.var_id, "price": c.ub_usd,
                                     "projected_outcomes": c.booking_outcomes, "projected_net": c.booking_net,
                                     "components": [{"ad_id": p["ad_id"], "scope_id": p["scope_id"], "spend": p["spend"],
                                                     "outcomes": p["outcomes"], "num": p["num"], "den": p["den"]} for p in c.components]})
        for p in c.parts():
            amt = v * F(p["spend"])
            k = (p["ad_id"], p["scope_id"])
            row = merged.setdefault(k, {"ad_id": k[0], "scope_id": k[1], "amount": Fraction(0), "var_ids": [], "kind": c.kind})
            row["amount"] += amt
            row["var_ids"].append(c.var_id)
            if row["kind"] != c.kind:
                row["kind"] = "mixed"
    allocs = [dict(r, var_id=r["var_ids"][0]) for r in merged.values() if r["amount"] > 0]
    allocs.sort(key=lambda a: (-a["amount"], a["scope_id"], a["ad_id"]))
    total = sum((a["amount"] for a in allocs), Fraction(0))
    plan_status = "held" if model.hold_all else status
    return Plan(allocs, model.budget - total, stages, [c["check"] for c in checks if c.get("binding")], checks,
                plan_status, solver, model.assumptions, selected_options)


def relaxation_effects(model: CompiledModel, plan: Plan) -> dict[str, bool]:
    """For each binding limit (budget, cap, ad limit): does relaxing THAT ONE alone change the allocation?
    Ground truth for "the plan would change if ..." statements: with two limits binding together, lifting one alone changes nothing.
    A limit is held twice in the model (a row and the variable bound derived from it); both are lifted together."""
    key = lambda p: sorted((a["ad_id"], a["scope_id"], str(a["amount"])) for a in p.allocations)
    base, out = key(plan), {}
    reach = max(Fraction(1000), 10 * model.budget + sum((c.ub_usd or Fraction(0) for c in model.candidates), Fraction(0)))
    big = lambda x: x + reach   # large enough to admit any block the model could buy
    covered = set()
    # every spend limit is tried, binding or not: a slack cap can still be what keeps an indivisible block out of the plan
    for row in [r for r in model.rows if r.op == "<=" and not r.row_id.startswith(("hold:", "block:", "excl:", "overlap:", "rate:"))]:
        rid = row.row_id
        lift = (lambda x: x * 1000 + Fraction(10 ** 6)) if rid.startswith("capacity:") else big   # outcome units are not dollars
        rows = [dataclasses.replace(r, rhs=lift(r.rhs)) if r is row else r for r in model.rows]
        own_bound = rid.startswith(("adlimit:", "ub:"))   # only an ad limit is held twice; a scope cap or budget of equal value is a different limit
        cands = [dataclasses.replace(c, ub_usd=big(c.ub_usd)) if own_bound and c.var_id in row.coeffs and c.ub_usd == row.rhs else c for c in model.candidates]
        relaxed = dataclasses.replace(model, rows=rows, candidates=cands, **({"budget": big(model.budget)} if rid == "budget" else {}))
        out[rid] = key(solve(relaxed)) != base
        if own_bound and len(row.coeffs) == 1:
            covered |= set(row.coeffs)
    spent = {(a["ad_id"], a["scope_id"]): a["amount"] for a in plan.allocations}
    for c in model.candidates:
        if c.kind == "divisible" and c.ub_usd is not None and c.var_id not in covered and spent.get((c.ad_id, c.scope_id)) == c.ub_usd:
            cands = [dataclasses.replace(x, ub_usd=big(x.ub_usd)) if x.var_id == c.var_id else x for x in model.candidates]
            out[f"adlimit:{c.ad_id}|{c.scope_id}"] = key(solve(dataclasses.replace(model, candidates=cands))) != base
    return out
