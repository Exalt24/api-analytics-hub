"""The search queries a tenant's synced properties were found by: the most clicked, and the ones like a given text."""
from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Query, Request

from app import access_rules, similar_queries
from app.api.auth import Principal, requires

router = APIRouter()

#: How many days of synced search rows the figures cover.
DAYS = 28
TOP = 15
#: The least likeness a query needs to be listed, unless it holds the words asked for. Unrelated texts score under this 99 times in 100.
CLOSE = 0.4

_FIGURES = (
    "select lower(key) as query, sum(clicks)::bigint as clicks, sum(impressions)::bigint as impressions, "
    "sum(position_milli * impressions)::numeric / nullif(sum(impressions), 0) as position_milli "
    # $2 is the first day a key held to a later month may see
    "from search_top_row where dimension = 'query' and observed_on >= greatest(current_date - $1::int, $2::date) %s group by lower(key)"
)


def _figures(row) -> dict:
    return {"query": row["query"], "clicks": row["clicks"], "impressions": row["impressions"],
            "position": round(float(row["position_milli"]) / 1000, 1) if row["position_milli"] is not None else None}


@router.get("/api/search")
async def search_queries(request: Request, like: str | None = Query(default=None, max_length=similar_queries.MAX_QUERY_LENGTH),
                         principal: Principal = Depends(requires("read:kpis"))):
    async with request.app.state.db.tenant(principal.tenant_id) as conn:
        floor = access_rules.first_day(principal)
        top = await conn.fetch(_FIGURES % "" + " order by clicks desc, impressions desc, query limit $3", DAYS, floor, TOP)
        matches = None
        if like and like.strip():
            # rows synced before vectors were written at sync time get theirs on the first lookup
            missing = await conn.fetch(
                "select distinct key from search_top_row t where dimension = 'query' and length(key) <= $1 "
                "and not exists (select 1 from query_embedding e where e.query_text = lower(btrim(regexp_replace(t.key, '\\s+', ' ', 'g')))) limit 2000",
                similar_queries.MAX_QUERY_LENGTH)
            await similar_queries.store(conn, principal.tenant_id, [r["key"] for r in missing])
            near = await similar_queries.close(conn, like, TOP, CLOSE)
            known = {r["query"]: _figures(r) for r in await conn.fetch(_FIGURES % "and lower(key) = any($3::text[])", DAYS, floor, [n["query"] for n in near])}
            matches = [{**known.get(n["query"], {"query": n["query"], "clicks": 0, "impressions": 0, "position": None}),
                        "similarity": round(n["similarity"], 3)} for n in near]
    # `since` says the figures start at the key's first day and not a full DAYS back
    held = floor is not None and floor > date.today() - timedelta(days=DAYS)
    return {"days": DAYS, "since": floor.isoformat() if held else None, "top": [_figures(r) for r in top], "like": matches}
