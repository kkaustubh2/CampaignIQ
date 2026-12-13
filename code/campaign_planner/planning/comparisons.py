"""Comparison evidence and proposed experiment feasibility."""

import math
import re
from datetime import date, datetime, timedelta

from campaign_planner.evidence.placement import body_language
from campaign_planner.planning.request_terms import test_economics


def feasibility(p, lines, left):
    r = p["request"]
    notes = " ".join(sorted({x["limit"].get("reason", "") for x in lines}))
    arm, fee, deadline = test_economics(r, notes)
    start = re.search(r"begins (\d{4}-\d\d-\d\d)|(?:slot is|Start) ([A-Z][a-z]+ \d+)", notes)

    def parse(s):
        return datetime.strptime(s + " " + r["as_of"][:4], "%B %d %Y").date()

    def estimate(cost, need=None, available=None, daily=None):
        data = dict(
            estimated_cost_usd=cost,
            available_for_test_usd=left,
            fits_budget=cost <= left,
            balance_after_test_usd=left - cost,
        )
        if start and daily:
            day = date.fromisoformat(start[1]) if start[1] else parse(start[2])
            lag = re.search(r"allow (\w+) (?:more )?days after delivery", notes, re.I)[1]
            lag = int(lag) if lag.isdigit() else {"one": 1, "two": 2, "three": 3}[lag]
            duration = math.ceil(need / daily)
            end = day + timedelta(days=duration + lag)
            data.update(
                required_per_arm=need,
                available_per_arm=available,
                daily_per_arm=daily,
                fits_inventory=need <= available,
                start_date=str(day),
                delivery_days=duration,
                reporting_days=lag,
                result_date=str(end),
                fits_deadline=end <= date.fromisoformat(deadline) if deadline else None,
            )
        return data

    slots = {}
    for label, body in re.findall(r"(\w+) costs ([^.]+)", notes):
        nums = list(map(int, re.findall(r"\d+", body)))
        if len(nums) == 4:
            cost, need, a, b = nums
            available, daily = (
                (a, b)
                if body.index("available" if "available" in body else "approved")
                < body.index("per day")
                else (b, a)
            )
            slots[label] = estimate(cost, need, available, daily)
    if slots:
        feasible = [
            k
            for k, x in slots.items()
            if x["fits_budget"]
            and x.get("fits_inventory") is True
            and x.get("fits_deadline") is True
        ]
        choice = max(feasible, key=lambda k: slots[k]["required_per_arm"], default=None)
        return dict(slots=slots, selected_slot=choice, **slots[choice or next(iter(slots))])
    if arm is None:
        return {}
    sample = re.search(
        r"(?:must book|slot takes) (\d+).*?with (\d+) available.*?(\d+) (?:assigned )?per arm (?:each|per) day",
        notes,
    )
    cost = 2 * arm + fee
    return estimate(cost, *map(int, sample.groups() if sample else ()))


def analyzed(p, lines):
    results = []
    for cid in sorted({t["comparison_id"] for t in p["ab_tests"]}):
        tests = [t for t in p["ab_tests"] if t["comparison_id"] == cid]
        arms = sorted({t["arm_id"] for t in tests})
        if len(arms) < 2:
            continue
        findings = []
        varied = []
        fixed = []
        for arm in arms:
            group = [t for t in tests if t["arm_id"] == arm]
            ids = [t["delivery_id"] for t in group]
            varied.append(group[0]["changed_element"])
            fixed.append(group[0]["held_fixed"])
            for x in lines:
                m = x["metric"]
                if not set(ids).intersection(m["delivery_ids"]):
                    continue
                s = m["secondary"]
                primary = m["primary"]
                description = (
                    f"{arm} ({', '.join(m['delivery_ids'])}, {m['ad_variant_id']}) "
                    f"${m['spend_usd']:g}, {m['qualifying_outcomes'] if m['qualifying_outcomes'] is not None else 'unsettled'} outcomes, "
                    f"{primary['name']} {primary['value'] if primary['value'] is not None else primary['status']}, "
                    f"{s['name']} {str(s['numerator']) + '/' + str(s['denominator']) + ' = ' + str(s['value']) + '%' if s['value'] is not None else s['status']} "
                    f"({ {True: 'passes', False: 'fails', None: 'unresolved'}[s['meets_limit']] })."
                )
                if x["cue"]:
                    description += " " + x["cue"] + "."
                if len(group) > 1:
                    description += " " + (
                        "Pooled using total spend, qualifying counts and reviewed denominators."
                        if len(m["delivery_ids"]) > 1
                        else "Reported as a separate delivery."
                    )
                findings.append(description)
            if len(group) > 1:
                findings.append(group[-1]["assignment_method"])
        caveat = "Compare whole presentations unless the assignment isolates one change."
        if any("refill delivery" in t["assignment_method"].lower() for t in tests):
            caveat = "Refill totals are descriptive only. Rerun on disjoint randomized cohorts before crediting the edit."
        elif any("added an opening line" in t["changed_element"].lower() for t in tests):
            caveat = "The opening line is the tested change. Require mature results in the same audience before extending it."
        trial = [
            x for x in lines if any(t["delivery_id"] in x["metric"]["delivery_ids"] for t in tests)
        ]
        arm_by_delivery = {t["delivery_id"]: t["arm_id"] for t in tests}
        trial.sort(
            key=lambda x: min(
                arm_by_delivery[d] for d in x["metric"]["delivery_ids"] if d in arm_by_delivery
            )
        )
        # The catalog is the check on what was actually served. A design
        # description alone may omit a second change such as the CTA.
        if len(trial) == 2:
            left, right = trial
            changes = []
            for field, label in (
                ("cta", "CTA"),
                ("ad_copy", "body copy"),
                ("media_path", "attachment"),
            ):
                a, b = left["ad"][field], right["ad"][field]
                if a != b:
                    changes.append(label)
                    if field == "cta":
                        varied.append(f"CTA from {a or 'no button'} to {b or 'no button'}")
            if left["cue"] and right["cue"] and left["cue"] != right["cue"]:
                varied.append(f"{left['cue']} versus {right['cue']}")
                if "attachment" not in changes:
                    changes.append("playback window")
            if any("edition and destination" in t["changed_element"] for t in tests):
                changes.append("PDF destination")
                varied.append("Advertised edition and download destination")
                fixed = [f.split("The destination was chosen")[0].strip() for f in fixed]
            if "attachment" in changes and "cup composition and featured flavor" in str(varied):
                changes.extend(["cup composition", "featured flavor"])
            if len(changes) > 1:
                caveat = (
                    "The "
                    + " and ".join(changes)
                    + " changed together. Credit the package only. Retest one element at a time."
                )
            elif len(changes) == 1 and "added an opening line" not in str(varied).lower():
                caveat = f"The observed contrast concerns the {changes[0]} within this assignment. Do not transfer it to another audience without a new test."
        language_difference = len({body_language(x["ad"]) for x in trial}) > 1
        if language_difference:
            languages = [
                "Telugu" if re.search("[\u0c00-\u0c7f]", x["ad"]["ad_copy"] or "") else "English"
                for x in trial
            ]
            varied.append(
                "Body copy: "
                + " versus ".join(
                    f"{x['ad']['ad_id']} {language}" for x, language in zip(trial, languages)
                )
            )
            settings = {x["scope"]["language"] for x in trial}
            labels = {x["ad"]["cta"] for x in trial}
            caveat = "Audience language " + ", ".join(sorted(settings)) + ". "
            if len(labels) > 1 or len(settings) > 1:
                caveat += (
                    "The changed CTA or audience confounds translation. Compare full versions only."
                )
            else:
                caveat += "The shared CTA and audience support a local copy-language comparison."
        if len(trial) == 2 and all(x["metric"]["primary"]["value"] is not None for x in trial):
            best = max(trial, key=lambda x: x["score"])
            if trial[0]["score"] == trial[1]["score"]:
                caveat += " Historical efficiency is tied."
            else:
                caveat += f" {best['ad']['ad_id']} leads on historical return per dollar."
            if best["metric"]["primary"]["name"] == "cost_per_outcome":
                difference = abs(
                    trial[0]["metric"]["primary"]["value"] - trial[1]["metric"]["primary"]["value"]
                )
                caveat += f" The observed cost gap is ${difference:.2f} per qualifying outcome."
            if trial[0]["metric"]["spend_usd"] == trial[1]["metric"]["spend_usd"]:
                gap = abs(
                    trial[0]["metric"]["qualifying_outcomes"]
                    - trial[1]["metric"]["qualifying_outcomes"]
                )
                caveat += f" The difference at equal spend was {gap} qualifying outcomes."
            if best["issues"]:
                caveat += (
                    f" {best['ad']['ad_id']} cannot roll out because of "
                    + ", ".join(best["issues"])
                    + "."
                )
        if any("refill delivery" in a["assignment_method"].lower() for a in tests):
            caveat += " The retained delivery alone is a selected subset. The original randomized comparison cannot be recovered by dropping the refill."
        elif any(
            x["metric"]["secondary"]["status"] == "pending"
            or x["metric"]["primary"]["status"] == "pending"
            for x in trial
        ):
            caveat += " Do not declare a rollout winner while the qualifying result or limit review remains open."
        if any(x.get("spec") for x in trial):
            ready = [x["ad"]["ad_id"] for x in trial if not x["issues"]]
            caveat += (
                " Current placement clearance and quality checks allow "
                + (", ".join(ready) if ready else "neither arm")
                + "."
            )
        # Report a signed effect in recorded arm order. Keep invalid
        # assignments disaggregated and avoid treating projections as results.
        ordered = []
        for arm in arms:
            members = {t["delivery_id"] for t in tests if t["arm_id"] == arm}
            metrics = [x["metric"] for x in trial if set(x["metric"]["delivery_ids"]) == members]
            if len(metrics) == 1:
                ordered.append(metrics[0])
        if len(arms) == len(ordered) == 2 and all(
            m["primary"]["status"] == "confirmed" and m["secondary"]["status"] == "confirmed"
            for m in ordered
        ):
            primary, secondary = [
                ordered[1][k]["value"] - ordered[0][k]["value"] for k in ("primary", "secondary")
            ]
            caveat += f" {arms[1]} minus {arms[0]}: {primary:+.4f} {ordered[0]['primary']['unit']} on the primary metric and {secondary:+.4f} percentage points on the secondary rate."
        results.append(
            dict(
                status="analyzed",
                comparison_id=cid,
                arms=arms,
                varied=varied,
                held_fixed=list(dict.fromkeys(fixed)),
                finding=" ".join(findings + [caveat]),
            )
        )
    return results
