"""Review §4 counterexamples + brute-force cross-checks of the LP/MILP engine (synthetic, model-free)."""
import itertools
import random
from fractions import Fraction as Fr

from campaign_agent.metrics import calc_reservation
from campaign_agent.optimize import relaxation_effects, solve, verify
from campaign_agent.spec import Candidate, CompiledModel, LinearRow


def div(v, rate, ub=None, num=None, den=None, market=None, net=None):
    return Candidate(f"x:{v}", v, market or "s", "divisible", None if ub is None else Fr(ub), Fr(rate), None if net is None else Fr(net),
                     None if num is None else Fr(num), None if den is None else Fr(den), market=market or "s")


def blk(v, price, outcomes, net=None, num=None, den=None, market=None):
    return Candidate(f"y:{v}", v, market or "s", "booking", Fr(price), Fr(0), None, booking_outcomes=outcomes,
                     booking_net=None if net is None else Fr(net), booking_num=None if num is None else Fr(num),
                     booking_den=None if den is None else Fr(den), market=market or "s")


def model(cands, rows, budget, objective="max_confirmed_outcomes", ordering="utilization_first"):
    spend = lambda c: c.ub_usd if c.kind == "booking" else Fr(1)
    rows = [LinearRow("budget", {c.var_id: spend(c) for c in cands}, "<=", Fr(budget), "budget")] + rows
    rows += [LinearRow(f"ub:{c.var_id}", {c.var_id: Fr(1)}, "<=", c.ub_usd, "ub") for c in cands if c.kind == "divisible" and c.ub_usd is not None]
    return CompiledModel("case_t", objective, ordering, Fr(budget), cands, rows, [], [], [], {})


def alloc(plan):
    return {a["var_id"]: a["amount"] for a in plan.allocations}


def test_crossing_caps_defeat_greedy():
    c = [div("A", 6, 1), div("B", 5, 1), div("C", 5, 1)]
    rows = [LinearRow("AB", {"x:A": Fr(1), "x:B": Fr(1)}, "<=", Fr(1), "g1"), LinearRow("AC", {"x:A": Fr(1), "x:C": Fr(1)}, "<=", Fr(1), "g2")]
    p = solve(model(c, rows, 2))
    assert alloc(p) == {"x:B": 1, "x:C": 1}   # greedy would take A (=6) instead of 10


def test_fractional_vertex_resolved_on_cent_grid():
    c = [div("A", 1), div("B", Fr(1, 10**6))]
    rows = [LinearRow("sum", {"x:A": Fr(1), "x:B": Fr(1)}, "<=", Fr(1), "g"),
            LinearRow("rate", {"x:A": Fr(1), "x:B": Fr(-2)}, "<=", Fr(0), "r")]   # LP vertex A = 2/3 dollar
    p = solve(model(c, rows, 1))
    assert p.status == "optimal" and "cent-grid" in p.solver
    assert all((v * 100).denominator == 1 for v in alloc(p).values()) and all(v["ok"] for v in p.verification)
    assert alloc(p)["x:A"] == Fr(66, 100)


def test_integer_triangle_whole_blocks():
    c = [blk("A", 1, 1), blk("B", 1, 1), blk("C", 1, 1)]
    rows = [LinearRow(n, {f"y:{a}": Fr(1), f"y:{b}": Fr(1)}, "<=", Fr(1), n) for n, a, b in (("ab", "A", "B"), ("ac", "A", "C"), ("bc", "B", "C"))]
    p = solve(model(c, rows, 10))
    assert len(p.allocations) == 1 and p.total == 1   # LP relaxation would book 0.5 of each


def test_whole_blocks_contribution_vs_count():
    # A: 9 outcomes, contribution 5 - incentive 1 -> 26 ; B: 8 outcomes, 7 - 1 -> 38
    c = [blk("A", 10, 9, net=9 * 4 - 10), blk("B", 10, 8, net=8 * 6 - 10)]
    rows = [LinearRow("excl", {"y:A": Fr(1), "y:B": Fr(1)}, "<=", Fr(1), "excl")]
    assert set(alloc(solve(model(c, rows, 20, "net_value")))) == {"y:B"}
    assert set(alloc(solve(model(c, rows, 20, "max_confirmed_outcomes")))) == {"y:A"}


def test_floor_rounding_reverses_ranking():
    a = calc_reservation(price=10, hist_outcomes=29, hist_spend=100, unit_contribution=6)   # 2.9 -> 2
    b = calc_reservation(price=10, hist_outcomes=30, hist_spend=100, unit_contribution=5)   # 3.0 -> 3
    assert (a["projected_outcomes"], a["net_usd"], b["projected_outcomes"], b["net_usd"]) == (2, 2.0, 3, 5.0)
    c = [blk("A", 10, 2, net=2), blk("B", 10, 3, net=5)]
    rows = [LinearRow("excl", {"y:A": Fr(1), "y:B": Fr(1)}, "<=", Fr(1), "excl")]
    assert set(alloc(solve(model(c, rows, 10, "net_value")))) == {"y:B"}


def test_negative_net_blocks_held_back():
    c = [blk("A", 10, 1, net=-4)]
    p = solve(model(c, [], 10, "net_value"))
    assert p.allocations == [] and p.unallocated == 10


def test_portfolio_rate_vs_per_market():
    # A: 3 outcomes, 2/10 uninstalls; B: 2 outcomes, 0/10. Portfolio <=10%: both (2/20). Per-market <=12%: A alone fails.
    A, B = blk("A", 1, 3, num=2, den=10, market="m1"), blk("B", 1, 2, num=0, den=10, market="m2")
    L = Fr(10, 100)
    port = [LinearRow("rate", {"y:A": Fr(2) - L * 10, "y:B": Fr(0) - L * 10}, "<=", Fr(0), "portfolio")]
    assert set(alloc(solve(model([A, B], port, 2)))) == {"y:A", "y:B"}
    L2 = Fr(12, 100)
    market = port + [LinearRow("m1", {"y:A": Fr(2) - L2 * 10}, "<=", Fr(0), "m1"), LinearRow("m2", {"y:B": Fr(0) - L2 * 10}, "<=", Fr(0), "m2")]
    assert set(alloc(solve(model([A, B], market, 2)))) == {"y:B"}


def test_objective_ordering_utilization_vs_primary_first():
    c = [div("A", Fr(1, 2), 20), div("B", Fr(1, 10), 80)]
    u = solve(model(c, [], 100, "cost_per_outcome", "utilization_first"))
    assert alloc(u) == {"x:A": 20, "x:B": 80}
    p = solve(model(c, [], 100, "cost_per_outcome", "primary_first"))
    assert alloc(p) == {"x:A": 20}


def test_tightening_cap_never_expands_feasible_set():
    rnd = random.Random(7)
    for _ in range(20):
        c = [div(f"V{i}", Fr(rnd.randint(1, 9), 10), rnd.randint(1, 5)) for i in range(4)]
        rows = [LinearRow("g", {"x:V0": Fr(1), "x:V2": Fr(1)}, "<=", Fr(rnd.randint(1, 6)), "g")]
        loose = model(c, rows, rnd.randint(2, 12))
        tight_rows = rows + [LinearRow("extra", {"x:V1": Fr(1), "x:V3": Fr(1)}, "<=", Fr(rnd.randint(0, 3)), "t")]
        tight = model(c, tight_rows, loose.budget)
        pt = solve(tight)
        vals = {v: alloc(pt).get(v, Fr(0)) for v in (x.var_id for x in c)}
        assert all(r["ok"] for r in verify(loose, vals))        # tight plan is feasible for the loose model
        pl = solve(loose)
        out = lambda p: sum(x.outcomes_per_usd * alloc(p).get(x.var_id, 0) for x in c)
        assert out(pl) >= out(pt)


def test_milp_matches_bruteforce_on_small_block_instances():
    rnd = random.Random(11)
    for _ in range(40):
        c = [blk(f"B{i}", rnd.randint(1, 6), rnd.randint(0, 9), net=rnd.randint(-5, 9)) for i in range(5)]
        rows = []
        for j in range(2):
            mem = rnd.sample(range(5), 3)
            rows.append(LinearRow(f"g{j}", {f"y:B{i}": Fr(1) for i in mem}, "<=", Fr(rnd.randint(1, 2)), "g"))
        m = model(c, rows, rnd.randint(3, 15), "net_value")
        best = max(sum(x.booking_net for x, s in zip(c, pick) if s)
                   for pick in itertools.product((0, 1), repeat=5)
                   if all(r["ok"] for r in verify(m, {x.var_id: Fr(s) for x, s in zip(c, pick)})))
        p = solve(m)
        got = sum(next(x.booking_net for x in c if x.var_id == a["var_id"]) for a in p.allocations)
        assert got == best and all(v["ok"] for v in p.verification)


def test_lp_matches_bruteforce_on_cent_grid():
    rnd = random.Random(5)
    for _ in range(25):
        c = [div(f"V{i}", Fr(rnd.randint(1, 9)), Fr(rnd.randint(0, 6), 100)) for i in range(3)]
        rows = [LinearRow("g", {"x:V0": Fr(1), "x:V1": Fr(1)}, "<=", Fr(rnd.randint(0, 8), 100), "g")]
        m = model(c, rows, Fr(rnd.randint(0, 10), 100))
        grid = [[Fr(k, 100) for k in range(int(x.ub_usd * 100) + 1)] for x in c]
        best = max(sum(x.outcomes_per_usd * v for x, v in zip(c, pick)) for pick in itertools.product(*grid)
                   if all(r["ok"] for r in verify(m, {x.var_id: v for x, v in zip(c, pick)})))
        p = solve(m)
        assert sum(x.outcomes_per_usd * alloc(p).get(x.var_id, 0) for x in c) == best


def test_relaxation_effects_say_which_single_limit_would_change_the_plan():
    def bare(cands, extra, budget):   # candidate bounds only (as the real compiler emits ad limits), no duplicate ub rows
        rows = [LinearRow("budget", {c.var_id: Fr(1) for c in cands}, "<=", Fr(budget), "budget")] + extra
        return CompiledModel("case_t", "max_confirmed_outcomes", "utilization_first", Fr(budget), cands, rows, [], [], [], {})
    m = bare([div("A", 6, 80), div("B", 5, 80)], [LinearRow("scopecap:s", {"x:A": Fr(1), "x:B": Fr(1)}, "<=", Fr(100), "s")], 100)
    effects = relaxation_effects(m, solve(m))                              # budget and scope cap both bind at 100; A sits at its limit of 80
    assert effects["budget"] is False and effects["scopecap:s"] is False   # lifting one of two coincident limits changes nothing
    assert effects["adlimit:A|s"] is True                                  # A's own limit, alone, would let it take B's dollars
    m2 = bare([div("A", 6, 150)], [], 100)                                 # only the budget binds
    assert relaxation_effects(m2, solve(m2)) == {"budget": True}
    m3 = bare([div("A", 6, 50), div("B", 5, 80)], [], 100)                 # A's limit binds and the budget has room only because B is cheaper
    assert relaxation_effects(m3, solve(m3))["adlimit:A|s"] is True


def test_relaxing_a_limit_lifts_its_row_and_its_variable_bound_together():
    c = [div("A", 6, 80), div("B", 5, 80)]
    rows = [LinearRow("scopecap:s", {"x:A": Fr(1), "x:B": Fr(1)}, "<=", Fr(100), "s")]
    m = model(c, rows, 100)                        # `model` holds A's limit as BOTH a row ("ub:x:A") and a bound, like the real compiler
    effects = relaxation_effects(m, solve(m))
    assert effects["ub:x:A"] is True               # lifting only one of the two copies used to read as "no change"
    assert effects["budget"] is False and effects["scopecap:s"] is False


def test_a_scope_cap_equal_to_an_ad_limit_is_not_lifted_with_it():
    """case_546/575/505: scope cap and ad limit were both $72; lifting 'the scope cap' also lifted the ad limit and the prose claimed a change."""
    cands = [div("A", 6, 80, market="s"), div("B", 5, 80, market="t")]
    rows = [LinearRow("budget", {c.var_id: Fr(1) for c in cands}, "<=", Fr(100), "budget"),
            LinearRow("scopecap:s", {"x:A": Fr(1)}, "<=", Fr(80), "s")]
    m = CompiledModel("case_t", "max_confirmed_outcomes", "utilization_first", Fr(100), cands, rows, [], [], [], {})
    effects = relaxation_effects(m, solve(m))
    assert effects["scopecap:s"] is False          # A's own $80 limit still holds
    assert effects["adlimit:A|s"] is False         # and the ad limit alone changes nothing while the equal scope cap holds


def test_relaxation_sees_large_blocks_and_slack_caps():
    """Review F01: a $100 lift could not admit a $2,001 block, and a slack cap that excludes a block was never tried."""
    a, b = div("A", 1, 100), blk("B", 2001, 3000)
    rows = [LinearRow("budget", {"x:A": Fr(1), "y:B": Fr(2001)}, "<=", Fr(2500), "budget"),
            LinearRow("cap:shared", {"x:A": Fr(1), "y:B": Fr(2001)}, "<=", Fr(100), "shared")]
    m = CompiledModel("case_t", "max_confirmed_outcomes", "utilization_first", Fr(2500), [a, b], rows, [], [], [], {})
    plan = solve(m)
    assert alloc(plan) == {"x:A": Fr(100)}
    assert relaxation_effects(m, plan)["cap:shared"] is True
    slack = CompiledModel("case_t", "max_confirmed_outcomes", "utilization_first", Fr(2500), [a, b],
                          rows[:1] + [LinearRow("cap:blockonly", {"y:B": Fr(2001)}, "<=", Fr(100), "blockonly")], [], [], [], {})
    assert relaxation_effects(slack, solve(slack))["cap:blockonly"] is True
