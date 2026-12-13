"""Audit each plan against cutoff-filtered archive rows, with no planner imports."""

import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
from itertools import combinations

from campaign_planner.evidence.creative_location import location_check
from campaign_planner.planning.request_terms import terms

ZERO = Decimal(0)
CENT = Decimal(".01")


def verify(condition, message):
    if not condition:
        raise ValueError(message)


def number(value):
    verify(not isinstance(value, bool), "Boolean used as a number")
    result = Decimal(str(value))
    verify(result.is_finite(), "Nonfinite number")
    return result


def cash(value):
    result = number(value)
    verify(result >= ZERO and result == result.quantize(CENT), "Invalid USD amount")
    return result


def close_value(actual, expected, places=4):
    if expected is None:
        return actual is None
    return actual is not None and abs(number(actual) - expected) <= Decimal("0.5").scaleb(-places)


def total(rows, field):
    values = [row.get(field) if row else None for row in rows]
    return None if None in values else sum(values)


def status_for(rows, field):
    if not all(rows):
        return "unavailable"
    return "confirmed" if total(rows, field) is not None else "pending"


def meets(rate, operator, threshold):
    verify(operator in ("<=", ">="), "Unknown secondary operator")
    return rate <= threshold if operator == "<=" else rate >= threshold


def current(records, *, effective=False):
    if not records:
        return None
    order = (
        (lambda row: (row["effective_on"], row["reported_on"]))
        if effective
        else (lambda row: row["reported_on"])
    )
    return max(records, key=order)


def at_cutoff(record, as_of):
    return all(
        not record.get(field) or record[field] <= as_of
        for field in ("reported_on", "effective_on", "delivery_date")
    )


def position(item):
    return item["scope"]["scope_id"], item["ad_variant_id"]


@dataclass
class Cohort:
    key: tuple
    scope: dict
    ad: dict
    delivery_ids: frozenset
    spend: Decimal
    outcomes: int | None
    primary_status: str
    primary_value: Decimal | None
    secondary: dict
    report_ids: frozenset
    limit: dict | None
    ceiling: Decimal
    indivisible: bool
    projected: int | None
    margin: Decimal | None
    yield_per_dollar: Decimal
    blockers: list
    placement_uncertain: bool


class Audit:
    def __init__(self, packet):
        self.packet = packet
        self.r = packet["request"]
        self.rules = terms(self.r)
        self.budget = cash(self.r["budget_usd"])
        self.operator = self.r["secondary_operator"]
        self.bound = number(self.r["secondary_limit_pct"])
        self.cutoff = self.r["as_of"]
        prior_caps = [(day, amount) for day, amount in self.rules.shared_caps if day <= self.cutoff]
        self.available = min(self.budget, cash(max(prior_caps)[1])) if prior_caps else self.budget
        self.ids = {self.r["case_id"], self.r["campaign_id"]}
        for rows in packet.values():
            if isinstance(rows, list):
                for record in rows:
                    verify(
                        at_cutoff(record, self.cutoff),
                        "Archive contains evidence published after as_of",
                    )
                    self.ids.update(
                        record[k]
                        for k in (
                            "scope_id",
                            "ad_id",
                            "delivery_id",
                            "limit_id",
                            "report_id",
                            "comparison_id",
                            "segment_report_id",
                        )
                        if k in record
                    )

        ads = {ad["ad_id"]: ad for ad in packet["ads"]}
        scopes = {scope["scope_id"]: scope for scope in packet["scopes"]}
        deliveries = defaultdict(list)
        for row in packet["deliveries"]:
            deliveries[(row["scope_id"], row["ad_id"])].append(row)
        self.cohorts = {
            key: self.measure(key, scopes[key[0]], ads[key[1]], records)
            for key, records in deliveries.items()
        }

    def eligible(self, scope, ad):
        return (
            scope["case_id"] == self.r["case_id"]
            and scope["eligible"] == 1
            and ad["campaign_id"] == self.r["campaign_id"]
            and ad["ad_source"] == "campaign"
        )

    def settled(self, record, field):
        if not record or record.get("settles_on") and record["settles_on"] > self.cutoff:
            return None
        value = record.get(field)
        verify(value is None or type(value) is int and value >= 0, "Invalid report count")
        return value

    def measure(self, key, scope, ad, deliveries, *, excluded_projection=False):
        packet, r = self.packet, self.r
        sid, aid = key
        ids = frozenset(d["delivery_id"] for d in deliveries)
        verify(len(ids) == len(deliveries), "Duplicate archive delivery")
        spend = sum((cash(d["spend_usd"]) for d in deliveries), ZERO)
        limit = current(
            [x for x in packet["limits"] if (x["scope_id"], x["ad_id"]) == key], effective=True
        )
        scope_cap = (
            cash(scope["max_spend_usd"]) if scope["max_spend_usd"] is not None else self.budget
        )
        ad_cap = (
            cash(limit["max_spend_usd"])
            if limit and limit["max_spend_usd"] is not None
            else self.budget
        )
        verify(
            not limit or limit["remaining_capacity"] is None or limit["remaining_capacity"] >= 0,
            "Invalid inventory capacity",
        )
        ceiling = min(scope_cap, ad_cap, self.available)
        if limit and limit["remaining_capacity"] == 0:
            ceiling = ZERO
        reason = (limit["reason"] or "") if limit else ""
        indivisible = excluded_projection or bool(
            re.search(r"\bindivisible\b|\bfull\s+\$[\d.]+\s+booking\b", reason, re.I)
        )

        outcomes = [
            current(
                [
                    row
                    for row in packet["outcome_reports"]
                    if row["delivery_id"] == did
                    and row["event"] == r["success_event"]
                    and row["stage"] == "outcome"
                    and not (row["measurement_definition"] or "")
                    .casefold()
                    .startswith("operational dashboard")
                ]
            )
            for did in ids
        ]
        rates = [
            current(
                [
                    row
                    for row in packet["secondary_reports"]
                    if row["delivery_id"] == did and row["metric"] == r["secondary_metric"]
                ]
            )
            for did in ids
        ]
        report_ids = frozenset(row["report_id"] for row in outcomes + rates if row)
        counts = [self.settled(row, "count") for row in outcomes]
        n = sum(counts) if None not in counts else None
        primary_status = (
            "confirmed" if n is not None else "pending" if all(outcomes) else "unavailable"
        )
        num_rows = [self.settled(row, "numerator") for row in rates]
        num = sum(num_rows) if None not in num_rows else None
        den = total(rates, "denominator")
        for rate in rates:
            if rate and rate["denominator"] is not None:
                count = self.settled(rate, "numerator")
                verify(
                    rate["denominator"] >= 0 and (count is None or count <= rate["denominator"]),
                    "Impossible secondary counts",
                )
        state = status_for(rates, "numerator")
        if den == 0:
            state = "unavailable"
        elif all(rates) and num is None:
            state = "pending"
        if r["secondary_metric"].startswith("seven_day") and any(
            row and row["window_days"] < 7 for row in rates
        ):
            state = "partial_window"
        pct = Decimal(num * 100) / den if num is not None and den else None
        passes = (
            meets(pct, self.operator, self.bound)
            if state == "confirmed" and pct is not None
            else None
        )
        secondary = dict(
            status=state, numerator=num, denominator=den, value=pct, meets_limit=passes
        )
        if self.rules.partial_audit and den and num is None:
            initial, done = self.rules.partial_audit
            verify(0 <= initial <= done <= den, "Impossible adjudication counts")
            best, worst = Decimal(100 * initial) / den, Decimal(100 * (initial + den - done)) / den
            passes = meets(worst if self.operator == "<=" else best, self.operator, self.bound)
            secondary.update(
                status="partial_window",
                best_case_pct=best,
                worst_case_pct=worst,
                tolerable_additional=int(self.bound * den / 100) - initial,
                meets_limit=passes,
            )

        primary_value, projected, margin, efficiency = None, None, None, ZERO
        if n is not None and spend > ZERO:
            if indivisible:
                projected = int(ad_cap * n / spend)
                primary_status = "projected"
            price = ad_cap if indivisible else spend
            count = projected if indivisible else n
            if r["objective"] == "cost_per_outcome":
                primary_value = spend / n if n else None
                primary_status = primary_status if n else "unavailable"
                efficiency = Decimal(n) / spend
            elif r["objective"] == "net_value":
                signed_margin = re.search(r"\bContribution is \$([\d.]+)", reason, re.I)
                quoted = self.rules.contribution_by_ad.get(aid, 0)
                margin = number(
                    signed_margin[1] if signed_margin else r["outcome_value_usd"] or quoted
                )
                margin -= number(r["incentive_cost_usd"] or 0)
                primary_value = (margin * count - price).quantize(CENT)
                efficiency = primary_value / price if price else ZERO
            else:
                verify(r["objective"] == "max_confirmed_outcomes", "Unknown primary objective")
                primary_value = Decimal(count)
                efficiency = Decimal(n) / spend

        blockers = []
        if not self.eligible(scope, ad):
            blockers.append("ineligible scope or campaign ad")
        if not ceiling:
            blockers.append("no spend capacity")
        if indivisible and ad_cap > ceiling:
            blockers.append("full reservation exceeds an applicable cap")
        if not spend or n is None or n < self.rules.outcome_floor or efficiency <= ZERO:
            blockers.append("no supported positive return")
        if passes is not True:
            blockers.append("secondary limit not established")
        if r["secondary_metric"] == "first_attempt_assigned_test_link_share":
            routing = current(
                [
                    row
                    for row in packet["secondary_reports"]
                    if row["delivery_id"] in ids and row["metric"] == "live_mode_misrouting_rate"
                ]
            )
            live_count = self.settled(routing, "numerator")
            secondary["live_mode_misroutes"] = live_count
            if live_count != 0:
                blockers.append("separate live-mode audit not clear")
        if any(
            t["delivery_id"] in ids and "refill delivery" in t["assignment_method"].casefold()
            for t in packet["ab_tests"]
        ):
            blockers.append("refill assignment is unsupported")
        # When authorization depends on a natural-language creative condition,
        # the numeric auditor can verify only explicit machine-checkable rules.
        clause = self.rules.placement_spec or reason
        placement_uncertain = bool(
            self.rules.placement_spec
            or self.rules.prohibit_conflicting_address
            or re.search(
                r"trafficking handoff|approved package|placement sign-off|address|artwork|crop only",
                clause,
                re.I,
            )
        )
        if self.eligible(scope, ad):
            problems, restricted = self.check_catalog(ad, ids, clause)
            blockers.extend(problems)
            location = location_check(ad, scope, self.r, self.rules, limit)
            if location and location["crop_percent"] is None:
                observed = ", ".join(location["observed"])
                blockers.append(
                    f"storefront artwork shows {observed} but the placement requires {location['target']}"
                )
            placement_uncertain |= restricted
        return Cohort(
            key,
            scope,
            ad,
            ids,
            spend,
            n,
            primary_status,
            primary_value,
            secondary,
            report_ids,
            limit,
            ceiling,
            indivisible,
            projected,
            margin,
            efficiency,
            blockers,
            placement_uncertain,
        )

    def check_catalog(self, ad, ids, clause):
        spec = clause.casefold()
        paths = (ad["media_path"] or "").splitlines()
        problems = []
        if re.search(r"\b(?:requires|only|must use) (?:a )?caption-only\b", spec) and paths:
            problems.append("attachments violate signed caption-only clearance")
        if "exactly one image" in spec and (
            len(paths) != 1 or not paths[0].lower().endswith((".jpg", ".jpeg", ".png", ".webp"))
        ):
            problems.append("asset count or type violates signed clearance")
        duration = re.search(r"maximum (\d+(?:\.\d+)?)-second", spec)
        segments = [v for v in self.packet["video_segment_metrics"] if v["delivery_id"] in ids]
        if duration and segments:
            span = max(v["segment_end_ms"] for v in segments) - min(
                v["segment_start_ms"] for v in segments
            )
            if span > number(duration[1]) * 1000:
                problems.append("observed playback exceeds signed duration")
        language = re.search(r"\b(english|telugu) body copy\b", spec)
        if language:
            has_telugu = bool(re.search(r"[\u0c00-\u0c7f]", ad["ad_copy"] or ""))
            # Scripts other than Telugu or Latin are unresolved.
            english = bool(re.search(r"[A-Za-z]", ad["ad_copy"] or "")) and not has_telugu
            if (language[1] == "english" and has_telugu) or (language[1] == "telugu" and english):
                problems.append("copy language violates signed clearance")
        return problems, bool(duration or language)

    def check_metrics(self, metrics, refs):
        seen = set()
        for m in metrics:
            key = position(m)
            verify(key in self.cohorts and key not in seen, "Unknown or duplicate metric cohort")
            seen.add(key)
            c = self.cohorts[key]
            if (
                "reservation_usd" in m
                and not c.indivisible
                and not self.eligible(c.scope, c.ad)
                and any(
                    x.indivisible and self.eligible(x.scope, x.ad) for x in self.cohorts.values()
                )
            ):
                # Historical exports can include a full-block forecast for
                # excluded context in the same signed reservation scenario.
                records = [
                    d for d in self.packet["deliveries"] if d["delivery_id"] in c.delivery_ids
                ]
                c = self.measure(key, c.scope, c.ad, records, excluded_projection=True)
            ids = m["delivery_ids"]
            verify(
                len(ids) == len(c.delivery_ids) and set(ids) == c.delivery_ids,
                "Metric omits or substitutes cohort deliveries",
            )
            verify(
                (c.delivery_ids | c.report_ids) <= refs, "Metric misses a source-record citation"
            )
            verify(cash(m["spend_usd"]) == c.spend, "Historical spend mismatch")
            qualifying = m["qualifying_outcomes"]
            verify(
                qualifying is None
                if c.outcomes is None
                else type(qualifying) is int and qualifying == c.outcomes,
                "Qualifying outcome count mismatch",
            )
            primary, secondary = m["primary"], m["secondary"]
            expected_unit = "outcomes" if self.r["objective"] == "max_confirmed_outcomes" else "USD"
            verify(
                primary["name"] == self.r["objective"] and primary["unit"] == expected_unit,
                "Wrong primary metric or unit",
            )
            verify(
                primary["status"] == c.primary_status
                and close_value(
                    primary["value"], c.primary_value, 2 if c.margin is not None else 4
                ),
                "Primary value or status mismatch",
            )
            if c.margin is not None:
                verify(
                    close_value(m["margin_per_outcome_usd"], c.margin),
                    "Contribution per outcome mismatch",
                )
            if c.indivisible and c.projected is not None:
                cap = (
                    c.limit["max_spend_usd"]
                    if c.limit and c.limit["max_spend_usd"] is not None
                    else self.budget
                )
                verify(
                    m["projected_outcomes"] == c.projected
                    and cash(m["reservation_usd"]) == cash(cap),
                    "Indivisible forecast or reservation cost mismatch",
                )
            else:
                verify(
                    "reservation_usd" not in m and "projected_outcomes" not in m,
                    "Unquoted metric forecast",
                )
            verify(
                secondary["name"] == self.r["secondary_metric"]
                and secondary["unit"] == "percent"
                and secondary["operator"] == self.operator
                and number(secondary["limit"]) == self.bound,
                "Wrong secondary metric, unit or gate",
            )
            for name, value in c.secondary.items():
                got = secondary.get(name)
                correct = (
                    close_value(got, value)
                    if isinstance(value, Decimal)
                    else type(got) is type(value) and got == value
                )
                verify(correct, f"Secondary {name} mismatch for {key[1]} in {key[0]}")
        # Eligible campaign inventory needs complete metrics. Excluded or peer
        # records may be cited as context without a decision-metric row.
        required = {
            pair for pair, cohort in self.cohorts.items() if self.eligible(cohort.scope, cohort.ad)
        }
        verify(required <= seen, "Missing decision metrics for case inventory")

    def check_buy(self, row, refs):
        buys, scoped = {}, Counter()
        for line in row["allocations_json"]:
            key = position(line)
            verify(key not in buys and key in self.cohorts, "Duplicate or unknown placement")
            c = self.cohorts[key]
            verify(not c.blockers, f"Unsupported spend on {key}: {', '.join(c.blockers)}")
            spend = cash(line["allocation_usd"])
            verify(ZERO < spend <= c.ceiling, "Nonpositive spend or exceeded placement capacity")
            required = set(key) | c.delivery_ids | c.report_ids
            if c.limit:
                required.add(c.limit["limit_id"])
            verify(required <= refs, "Funded placement lacks required evidence citations")
            scoped[key[0]] += spend
            if c.scope["max_spend_usd"] is not None:
                verify(scoped[key[0]] <= cash(c.scope["max_spend_usd"]), "Scope cap exceeded")
            if c.indivisible:
                price = c.limit["max_spend_usd"]
                price = cash(price) if price is not None else self.budget
                verify(
                    len(row["allocations_json"]) == 1 and spend == price,
                    "Partially funded or combined indivisible reservation",
                )
            buys[key] = spend
        total_spend = sum(buys.values(), ZERO)
        verify(total_spend <= self.available, "Budget or dated shared cap exceeded")
        verify(
            total_spend + cash(row["unallocated_budget_usd"]) == self.budget,
            "Budget does not reconcile",
        )
        return buys

    def fixed_forecasts(self):
        """Map legal signed portfolios to their projected outcome totals."""
        standalone = self.rules.standalone
        options = [
            group for n in range(1, len(standalone) + 1) for group in combinations(standalone, n)
        ]
        if self.rules.bundle:
            options.append(self.rules.bundle)
        feasible = {frozenset(): 0}
        for option in options:
            records, totals = [], Counter()
            for price, aid, market, outcomes, den, bad in option:
                matching = [
                    c
                    for c in self.cohorts.values()
                    if c.key[1] == aid
                    and not c.blockers
                    and (c.scope["region"] or "").casefold() == market.casefold()
                ]
                if len(matching) != 1 or not 0 <= bad <= den or not den:
                    break
                c = matching[0]
                if cash(price) > c.ceiling or any(t[:2] == c.key for t in records):
                    break
                if self.rules.market_rate_limit is not None and not meets(
                    Decimal(100 * bad) / den, "<=", number(self.rules.market_rate_limit)
                ):
                    break
                totals[c.key[0]] += cash(price)
                scope_limit = c.scope["max_spend_usd"]
                if scope_limit is not None and totals[c.key[0]] > cash(scope_limit):
                    break
                records.append((*c.key, cash(price), outcomes, bad, den))
            else:
                if sum(totals.values()) <= self.available and meets(
                    Decimal(100 * sum(x[4] for x in records)) / sum(x[5] for x in records),
                    self.operator,
                    self.bound,
                ):
                    feasible[frozenset(records)] = sum(x[3] for x in records)
        return feasible

    def check_quality(self, row, buys):
        if self.rules.standalone:
            legal = self.fixed_forecasts()
            for line in row["allocations_json"]:
                verify(
                    all(
                        type(line[field]) is int
                        for field in (
                            "projected_outcomes",
                            "projected_numerator",
                            "projected_denominator",
                        )
                    ),
                    "A signed forecast requires integer counts",
                )
            submitted = frozenset(
                (
                    *position(b),
                    cash(b["allocation_usd"]),
                    b["projected_outcomes"],
                    b["projected_numerator"],
                    b["projected_denominator"],
                )
                for b in row["allocations_json"]
            )
            verify(submitted in legal, "Unsupported signed portfolio, price or forecast")
            certified = [
                value
                for option, value in legal.items()
                if all(not self.cohorts[line[:2]].placement_uncertain for line in option)
            ]
            verify(legal[submitted] >= max(certified), "Inferior signed portfolio")
            if legal[submitted] < max(legal.values()) or any(
                self.cohorts[line[:2]].placement_uncertain for line in submitted
            ):
                return None
            return "Signed portfolio maximizes the quoted qualifying forecast."
        for line in row["allocations_json"]:
            verify(
                not any(
                    k in line
                    for k in ("projected_numerator", "projected_denominator", "projected_outcomes")
                ),
                "Unquoted allocation forecast",
            )
        legal = [c for c in self.cohorts.values() if not c.blockers]
        uncertain = any(c.placement_uncertain for c in legal) or (
            self.rules.prohibit_conflicting_address and self.available > ZERO
        )
        legal = [c for c in legal if not c.placement_uncertain]

        # Integrate marginal value over the feasible cash at each rate.
        # This computes the optimum without constructing or replaying a plan.
        linear = [c for c in legal if not c.indivisible]
        rates = sorted({c.yield_per_dollar for c in linear}, reverse=True)
        prior_cash = linear_value = ZERO
        for rate in rates:
            sums = Counter()
            for c in linear:
                if c.yield_per_dollar >= rate:
                    sums[c.key[0]] += c.ceiling
            room = sum(
                (
                    min(
                        sums[s["scope_id"]],
                        cash(s["max_spend_usd"])
                        if s["max_spend_usd"] is not None
                        else self.available,
                    )
                    for s in self.packet["scopes"]
                ),
                ZERO,
            )
            used = min(self.available, room)
            linear_value += (used - prior_cash) * rate
            prior_cash = used
        terminal = [c for c in legal if c.indivisible]

        def block_value(c):
            return c.primary_value if c.margin is not None else Decimal(c.projected)

        optimum = max([linear_value, *(block_value(c) for c in terminal)])
        realized = sum(
            (
                block_value(self.cohorts[key])
                if self.cohorts[key].indivisible
                else spent * self.cohorts[key].yield_per_dollar
                for key, spent in buys.items()
            ),
            ZERO,
        )
        quality_epsilon = Decimal("0.00000001")
        verify(
            realized + quality_epsilon >= optimum,
            f"Inferior allocation under the observed rates ({realized:.4f} vs feasible {optimum:.4f})",
        )
        if uncertain:
            return None
        return "Allocation matches the best supported value under the dated limits."


def check_buy(packet, row):
    """Check only legal, cash-backed spend. Used by mutation tests."""
    audit = Audit(packet)
    audit.check_buy(row, {r["source_id"] for r in row["evidence_refs_json"]})


def check_audit_bounds(packet, row):
    """Compare partial audit bounds to the admissible range of final counts."""
    audit = Audit(packet)
    if audit.rules.partial_audit is None:
        return
    partial = {
        key: c.secondary for key, c in audit.cohorts.items() if "worst_case_pct" in c.secondary
    }
    checked = set()
    for metric in row["decision_metrics_json"]:
        key = position(metric)
        if key in partial:
            checked.add(key)
            expected, sec = partial[key], metric["secondary"]
            for name in ("best_case_pct", "worst_case_pct", "tolerable_additional"):
                verify(close_value(sec[name], expected[name]), f"Audit bounds mismatch: {name}")
            verify(sec["meets_limit"] is expected["meets_limit"], "Worst-case limit mismatch")
    verify(checked == partial.keys() and partial, "Missing partial cohort")
