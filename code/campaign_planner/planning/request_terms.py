"""Decode binding source clauses that have no columns in the request CSV."""

import calendar
import re
from dataclasses import dataclass, field
from datetime import date, datetime


MONEY = r"(?:\$\s*|\bUSD\s+)(\d+(?:,\d{3})*(?:\.\d{1,2})?)"
AD_ID = r"ad_\d+"
MARKET = r"[\w-]+(?:[ -][\w-]+)*?"
MONTH = "(?:" + "|".join(calendar.month_name[1:]) + ")"
CALENDAR_DATE = (
    rf"(?:\d{{4}}-\d{{2}}-\d{{2}}"
    rf"|{MONTH}\s+\d{{1,2}}(?:,?\s+\d{{4}})?"
    rf"|\d{{1,2}}\s+{MONTH}(?:\s+\d{{4}})?)"
)


def delivery_references(request):
    return tuple(dict.fromkeys(re.findall(r"\bdelivery_\d+\b", request["question"])))


def clauses(text):
    # A decimal point inside a price is not a sentence boundary.
    return re.split(r"(?<=[.!?])\s+|\n+", text)


def money(value):
    normalized = value.replace(",", "")
    return float(normalized) if "." in normalized else int(normalized)


def normalize_date(text, year):
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        return date.fromisoformat(text)
    value = text.replace(",", "")
    if not re.search(r"\b\d{4}$", value):
        value += f" {year}"
    template = "%B %d %Y" if text[0].isalpha() else "%d %B %Y"
    return datetime.strptime(value, template).date()


def shared_caps(text, year):
    records = []
    for clause in clauses(text):
        if not re.search(
            r"\b(?:shared|combined|joint|portfolio|aggregate)\s+(?:spend(?:ing)?\s+)?(?:cap|ceiling|limit)\b",
            clause,
            re.I,
        ):
            continue
        dates = re.findall(CALENDAR_DATE, clause, re.I)
        prices = re.findall(MONEY, clause, re.I)
        if len(dates) == len(prices) == 1:
            records.append((normalize_date(dates[0], year).isoformat(), money(prices[0])))
    return tuple(sorted(set(records)))


def audit_counts(text):
    for clause in clauses(text):
        adverse = re.search(
            r"\b(\d+)\s+(?:recorded\s+|observed\s+)?(?:misroutes?|routing errors?)\b", clause, re.I
        )
        reviewed = re.search(r"\b(\d+)\s+(?:have been\s+|were\s+)?adjudicated\b", clause, re.I)
        if adverse and reviewed:
            return int(adverse[1]), int(reviewed[1])
    return None


def booking_options(text):
    """Associate each quoted bookable ad/market with its own projected fields."""
    standalone, bundle = [], []
    cohort_counts = {}
    for clause in clauses(text):
        for num, den, region in re.findall(
            rf"\b(\d+)\s+(?:uninstalls?\s+)?from\s+(\d+)\s+({MARKET})\s+installs\b", clause, re.I
        ):
            cohort_counts[region.casefold()] = (int(den), int(num))
        for region, den, num in re.findall(
            rf"\bin\s+({MARKET})\s*[:,]\s*(\d+)\s+installs\s+and\s+(\d+)\s+(?:projected\s+|expected\s+)?uninstalls?\b",
            clause,
            re.I,
        ):
            cohort_counts[region.casefold()] = (int(den), int(num))

        # A second price/ad within a sentence opens a new offer, not another
        # spend term on the previous offer.
        pieces = re.split(
            rf"\band\s+(?=(?:\$|USD\b|(?:book|reserve|buy)\s+{AD_ID}\b))", clause, flags=re.I
        )
        for piece in pieces:
            ads = re.findall(rf"\b({AD_ID})\b", piece, re.I)
            costs = re.findall(MONEY, piece, re.I)
            if len(ads) != 1 or len(costs) != 1:
                continue
            aid = ads[0].lower()
            region = re.search(rf"\b{aid}\s+in\s+({MARKET})(?=\s+(?:for|at)\b|[:,])", piece, re.I)
            if not region:
                region = re.search(rf"\bon\s+({MARKET})\s+{aid}\b", piece, re.I)
            orders = re.search(r"\b(\d+)\s+(?:projected\s+)?qualifying orders\b", piece, re.I)
            if not orders:
                orders = re.search(r"\bfor\s+(\d+)\b", piece, re.I)
            if not region or not orders:
                continue
            item = (money(costs[0]), aid, region[1], int(orders[1]))
            installs = re.search(r"\b(\d+)\s+installs\b", piece, re.I)
            adverse = re.search(
                r"\b(?:with\s+)?(\d+)\s+(?:expected\s+|projected\s+)?uninstalls?\b", piece, re.I
            )
            if installs and adverse:
                standalone.append((*item, int(installs[1]), int(adverse[1])))
            else:
                bundle.append(item)
    if not standalone:
        return (), ()
    if bundle and any(region.casefold() not in cohort_counts for _, _, region, _ in bundle):
        raise ValueError("Bundle quote lacks a verified install/uninstall cohort")
    return (
        tuple(standalone),
        tuple((*item, *cohort_counts[item[2].casefold()]) for item in bundle),
    )


def creative_restrictions(text):
    required = re.search(
        r"\b(?:approval\s+requires\s+(?:the\s+)?shipped creative\s+to\s+"
        r"|(?:for\s+)?placement clearance,?\s+(?:the\s+)?(?:released|shipped)\s+ad\s+must\s+)"
        r"(?:use|rely on)\s*:?\s*([^.!?]+)",
        text,
        re.I,
    )
    address = re.search(
        r"\b(?:no other|no conflicting)\s+(?:store\s+)?address\b"
        r"|\b(?:does not|must not|cannot)\s+(?:display|show)\s+another\s+store['’]s\s+address\b",
        text,
        re.I,
    )
    uncropped = re.search(
        r"\b(?:run|shown|displayed)\s+in\s+full\b|\b(?:must|shall)\s+be\s+(?:used|shown|played)\s+uncropped\b",
        text,
        re.I,
    )
    return required[1].strip() if required else None, bool(address and uncropped)


def conditional_zero_test(text):
    for clause in clauses(text):
        gate = re.search(
            r"\b(ad_\d+)\s+(?:only if|contingent on|provided that)\b(.*)", clause, re.I
        )
        if (
            gate
            and re.search(r"\b(?:settled|confirmed|final report|confirming)\b", gate[2], re.I)
            and re.search(
                r"\b(?:count\s+of\s+(?:zero|0)|(?:zero|0)\s+(?:qualifying\s+)?outcomes)\b",
                gate[2],
                re.I,
            )
        ):
            return gate[1].lower()
    return None


@dataclass(frozen=True)
class RequestTerms:
    shared_caps: tuple = ()
    outcome_floor: int = 1
    partial_audit: tuple | None = None
    contribution_by_ad: dict = field(default_factory=dict)
    placement_spec: str | None = None
    prohibit_conflicting_address: bool = False
    standalone: tuple = ()
    bundle: tuple = ()
    market_rate_limit: float | None = None
    zero_outcome_test_ad: str | None = None


def terms(request):
    text = request["question"]
    floor = re.search(
        r"\b(?:at least|no fewer than|minimum of)\s+(\d+)\s+(?:confirmed|settled|verified)\s+outcomes\b",
        text,
        re.I,
    )
    market = re.search(
        r"\b(?:"
        r"(\d+(?:\.\d+)?)\s*%\s+uninstall\s+(?:cap|limit)\s+in\s+(?:every|each)\s+funded market"
        r"|(?:market-by-market|per-market)\s+uninstall\s+(?:cap|limit)\s+of\s+(\d+(?:\.\d+)?)\s*%)",
        text,
        re.I,
    )
    spec, address = creative_restrictions(text)
    standalone, bundle = booking_options(text)
    return RequestTerms(
        shared_caps=shared_caps(text, request["as_of"][:4]),
        outcome_floor=int(floor[1]) if floor else 1,
        partial_audit=audit_counts(text),
        contribution_by_ad={
            ad.lower(): money(amount)
            for amount, ad in re.findall(
                rf"{MONEY}\s+(?:per qualifying unit\s+)?for\s+(ad_\d+)", text, re.I
            )
        },
        placement_spec=spec,
        prohibit_conflicting_address=address,
        standalone=standalone,
        bundle=bundle,
        market_rate_limit=float(market[1] or market[2]) if market else None,
        zero_outcome_test_ad=conditional_zero_test(text),
    )


def test_economics(request, notes):
    """Extract the quoted experiment price and any explicit result deadline."""
    text = request["question"]
    offer = text + " " + notes
    arm = re.search(
        rf"{MONEY}(?:\s+of media)?(?:\s+for each\s+arm|[ -]per[- ]arm|\s+per\s+(?:experimental|test)\s+group)",
        offer,
        re.I,
    )
    fee = re.search(
        rf"(?:\bone-time\s+{MONEY}|\bsetup\s+(?:is\s+|(?:fee|charge)\s+of\s+){MONEY})",
        offer,
        re.I,
    )
    deadline = None
    for clause in clauses(text):
        if not re.search(
            r"\b(?:results?|readout|verdict|review|settled|reporting)\b", clause, re.I
        ):
            continue
        match = re.search(rf"\b(?:by|on|no later than|due)\s+({CALENDAR_DATE})\b", clause, re.I)
        if match:
            deadline = normalize_date(match[1], request["as_of"][:4]).isoformat()
            break
    return (
        money(arm[1]) if arm else None,
        money(fee[1] or fee[2]) if fee else 0,
        deadline,
    )
