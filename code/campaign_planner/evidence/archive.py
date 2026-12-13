"""Read-only, point-in-time archive access."""

import csv
import re
import sqlite3
import subprocess

from campaign_planner.paths import DATA
from campaign_planner.planning.request_terms import delivery_references


def requests(sample=False):
    name = ("sample_" if sample else "") + "marketing_requests.csv"
    with (DATA / name).open() as f:
        return list(csv.DictReader(f))


def frame(path, seconds=0):
    asset = (DATA / path).resolve()
    if not asset.is_relative_to((DATA / "media").resolve()):
        raise ValueError(path)
    seek = ["-ss", str(seconds)] if seconds else []
    return subprocess.check_output(
        [
            "ffmpeg",
            "-v",
            "error",
            *seek,
            "-i",
            str(asset),
            "-frames:v",
            "1",
            "-vf",
            "scale=320:-2",
            "-f",
            "mjpeg",
            "-",
        ]
    )


class Archive:
    def __init__(self):
        self.db = {}
        for path in DATA.glob("*.sqlite"):
            db = sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)
            db.row_factory = sqlite3.Row
            self.db[path.stem] = db
        self.briefs = {}
        for path in (DATA / "campaign_briefs").glob("*.md"):
            brief = path.read_text()
            self.briefs[re.search(r"campaign_\d+", brief)[0]] = brief

    def close(self):
        for db in self.db.values():
            db.close()

    def rows(self, table, **filters):
        clauses, args = [], []
        for key, value in filters.items():
            if isinstance(value, (list, set)):
                clauses.append(key + " IN (" + ",".join("?" for _ in value) + ")")
                args.extend(value)
            else:
                op = "<=" if key in ("reported_on", "effective_on", "delivery_date") else "="
                clauses.append(key + op + "?")
                args.append(value)
        sql = "SELECT * FROM " + table + " WHERE " + " AND ".join(clauses)
        return [dict(row) for row in self.db[table].execute(sql, args)]

    def packet(self, r):
        date = r["as_of"]
        scopes = self.rows("case_scopes", case_id=r["case_id"])
        ids = [s["scope_id"] for s in scopes]
        deliveries = self.rows("delivery_report", scope_id=ids, delivery_date=date)
        refs = set(delivery_references(r))
        for d in self.rows("delivery_report", delivery_id=refs, delivery_date=date):
            if d["scope_id"] not in ids:
                scopes.extend(self.rows("case_scopes", scope_id=d["scope_id"]))
                deliveries.append(d)
        ads = self.rows("ads", ad_id={d["ad_id"] for d in deliveries})
        for peer in self.rows("ads", campaign_id=r["campaign_id"], ad_source="peer"):
            if peer not in ads:
                ads.append(peer)
        # Named peers without an explicit extract may have a comparable delivery.
        # Keep peer inventory separate and require a matching audience and channel.
        if not refs:
            targets = {
                (s["country"], s["region"], s["audience"], s["channel"])
                for s in scopes
                if s["eligible"]
            }
            peer_ids = {a["ad_id"] for a in ads if a["ad_source"] == "peer"}
            for d in self.rows("delivery_report", ad_id=peer_ids, delivery_date=date):
                s = self.rows("case_scopes", scope_id=d["scope_id"])[0]
                if (
                    s["case_id"] is None
                    and (s["country"], s["region"], s["audience"], s["channel"]) in targets
                ):
                    if s not in scopes:
                        scopes.append(s)
                    if d not in deliveries:
                        deliveries.append(d)
        limits = self.rows("ad_limits", scope_id=ids, effective_on=date, reported_on=date)
        reports = {
            table: self.rows(
                table, delivery_id=[d["delivery_id"] for d in deliveries], reported_on=date
            )
            for table in (
                "ab_tests",
                "outcome_reports",
                "secondary_reports",
                "video_segment_metrics",
            )
        }
        return dict(
            request=r,
            brief=self.briefs[r["campaign_id"]],
            scopes=scopes,
            ads=ads,
            deliveries=deliveries,
            limits=limits,
            **reports,
        )
