"""Claude's weekly P1 search terms (variety plan 2026-11-28 §2.7).

``plm studio propose-seeds`` runs on the host (P1's container has no Claude CLI). It reads
the titles P1 observed in the last week, asks Claude once for at most
:data:`MAX_SEEDS` new focus-music search queries, and hands them to P1's own Stage B
expansion (``market_intelligence.collection.seed_expansion.propose_from_observations``)
as a ``SeedProposer`` (:class:`ClaudeSeedProposer`): Claude only proposes; P1's
``validate_candidate_seed`` decides, the expansion cap applies, and an accepted term is
stored in ``market.market_queries`` (seed group ``expanded``, with ``proposed_by_model``,
``model_name``, ``model_version`` and the confidence) with its source observations in
``market_seed_evidence``. The job writes through the shared database, as P1's own jobs
do; no P1 endpoint is involved.

Weekly: a run within :data:`WEEK` of the last stored one is skipped (``--force`` runs
anyway), so a daily scheduler is safe. ``--dry-run`` shows Claude's proposals and P1's
decisions and writes nothing. Claude failing writes nothing; the log
(``data/director/log.jsonl``) says why.
"""

from __future__ import annotations

import json
import time
from collections.abc import Callable, Mapping, Sequence
from datetime import datetime, timedelta
from typing import Any, Final

from market_intelligence.collection.seed_expansion import (
    SeedProposal,
    propose_from_observations,
)
from market_intelligence.domain.enums import QueryType
from market_intelligence.storage.repositories import load_observations, load_queries
from sqlalchemy.orm import Session

from .director import Director, DirectorUnavailable, Reply
from .director_jobs import failure_reason, read_once

__all__ = ["MAX_SEEDS", "PROPOSER", "ClaudeSeedProposer", "run_propose_seeds"]

MAX_SEEDS: Final = 25
WEEK: Final = timedelta(days=7)
PROPOSER: Final = "claude_director"
"""``proposed_by_model`` of every term Claude proposed."""
MAX_TITLES: Final = 80
"""The newest distinct titles shown to Claude."""
_TYPES: Final = [t.value for t in QueryType if t is not QueryType.ARTIST_ADJACENT_TERM]

SEEDS_SYSTEM: Final = (
    "You research YouTube search language for a channel of instrumental deep-focus "
    "electronic music for work and study (focus, deep work, coding, studying, reading, "
    "concentration; electronic sub-styles such as future garage, chillstep, downtempo "
    "synth, minimal electronic, ambient breakbeat, organic electronic, piano and synth). "
    "From the titles of videos the channel's market research collected recently, propose "
    "up to 25 new YouTube search queries that viewers of this kind of music type and that "
    "the research does not run yet: one to four words each, in English, about focus or "
    "work music, its sub-styles, uses or listening situations. No artist, channel or song "
    "names; no vocal, lyrics, sleep, meditation, relaxation or health-claim terms; nothing "
    "outside instrumental focus electronic music. For each give its query type, your "
    "confidence from 0 to 1 that it finds relevant focus-music videos, and the numbers of "
    "the titles it comes from. Answer only with the requested JSON.")

SEEDS_SCHEMA: Final[dict[str, Any]] = {
    "type": "object",
    "properties": {
        "seeds": {"type": "array", "maxItems": MAX_SEEDS, "items": {
            "type": "object",
            "properties": {"term": {"type": "string"},
                           "query_type": {"type": "string", "enum": _TYPES},
                           "confidence": {"type": "number"},
                           "sources": {"type": "array", "items": {"type": "integer"}}},
            "required": ["term", "query_type", "confidence", "sources"]}},
        "review": {"type": "string"}},
    "required": ["seeds", "review"]}

Ask = Callable[[str, str, Mapping[str, Any]], Reply]


class ClaudeSeedProposer:
    """A P1 ``SeedProposer``: Claude proposes terms from the observed texts; each keeps
    the observations of the texts it came from (``lineage``: text -> raw observation
    ids). ``proposals`` holds the last call's terms, in the order P1 decides them."""

    def __init__(self, ask: Ask, *, model: str,
                 lineage: Mapping[str, Sequence[str]] | None = None,
                 existing: Sequence[str] = ()) -> None:
        self.ask, self.model = ask, model
        self.lineage = dict(lineage or {})
        self.existing = list(existing)
        self.proposals: list[SeedProposal] = []
        self.review = ""

    def __call__(self, texts: Sequence[str]) -> list[SeedProposal]:
        numbered = "\n".join(f"{n}: {' '.join(t.split())[:200]}" for n, t in enumerate(texts))
        reply = self.ask(SEEDS_SYSTEM, (
            "Propose new search queries for the market research.\n\n"
            "Queries it already runs (do not repeat them): "
            f"{json.dumps(self.existing[:200], ensure_ascii=False)}\n\n"
            f"Titles it observed recently, numbered:\n{numbered}\n\n"
            "Return seeds (at most 25: term, query_type, confidence, sources: the title "
            "numbers) and review: one sentence on what the titles have in common."),
            SEEDS_SCHEMA)
        seeds = reply.answer.get("seeds")
        if not isinstance(seeds, list):
            raise DirectorUnavailable("invalid_answer", "no list of seeds")
        out: list[SeedProposal] = []
        for seed in seeds:
            if len(out) >= MAX_SEEDS:
                break
            if not isinstance(seed, dict) or seed.get("query_type") not in _TYPES:
                continue
            sources = [texts[i] for i in seed.get("sources") or []
                       if isinstance(i, int) and 0 <= i < len(texts)]
            try:
                confidence = min(1.0, max(0.0, float(seed.get("confidence") or 0.0)))
            except (TypeError, ValueError):
                confidence = 0.0
            out.append(SeedProposal(
                term=" ".join(str(seed.get("term") or "").split()),
                query_type=QueryType(seed["query_type"]),
                source_observation_ids=tuple(dict.fromkeys(
                    raw for text in sources for raw in self.lineage.get(text, ()))),
                proposed_by_model=PROPOSER, model_name=self.model,
                model_version=reply.model or self.model, confidence=confidence))
        self.proposals = out
        self.review = " ".join(str(reply.answer.get("review") or "").split())[:300]
        return out


def _source_id(session: Session) -> str:
    from market_intelligence.cli import _ensure_source  # P1's own source row

    return _ensure_source(session)


def run_propose_seeds(session: Session, *, director: Director, now: datetime,
                      days: int = 7, dry_run: bool = False,
                      force: bool = False) -> dict[str, Any]:
    """One weekly round (module docstring); commits unless ``dry_run``."""
    began = time.monotonic()
    state = None if director.log_path is None else director.log_path.parent / "seeds.json"
    last = read_once(state)
    if not (force or dry_run) and last and now - datetime.fromisoformat(
            str(last["at"])) < WEEK:
        return {"skipped": f"the last run was at {last['at']} (weekly; --force to run now)"}
    source_id = _source_id(session)
    lineage: dict[str, list[str]] = {}
    for obs in reversed(load_observations(session, source_id=source_id,
                                          since=now - timedelta(days=days))):
        title = " ".join((obs.text_title or "").split())
        if title and (title in lineage or len(lineage) < MAX_TITLES):
            lineage.setdefault(title, []).append(obs.raw_observation_id)
    existing = [str(row["query_text"]) for row in load_queries(
        session, source_id=source_id, active_only=False)]
    proposer = ClaudeSeedProposer(director._ask, model=director.model, lineage=lineage,
                                  existing=existing)
    try:
        if not lineage:
            raise DirectorUnavailable("no_observations", f"P1 observed nothing in {days} days")
        decisions = propose_from_observations(
            session, source_id=source_id, proposer=proposer, titles=list(lineage),
            descriptions=(), parent_query_id=None, max_new_seeds=MAX_SEEDS)
    except Exception as exc:  # noqa: BLE001 - nothing is submitted; the log says why
        session.rollback()
        reason = failure_reason(exc)
        director._log(what="seed_terms", ok=False, fallback=reason, model=director.model,
                      accepted=0, seconds=round(time.monotonic() - began, 1))
        return {"error": reason}
    seeds = [{"term": p.term, "query_type": p.query_type.value,
              "confidence": p.confidence, "observations": len(p.source_observation_ids),
              "accepted": d.accepted, "reason": d.reason}
             for p, d in zip(proposer.proposals, decisions, strict=True)]
    accepted = sum(1 for s in seeds if s["accepted"])
    if dry_run:
        session.rollback()
    else:
        session.commit()
        if state is not None:
            state.parent.mkdir(parents=True, exist_ok=True)
            state.write_text(json.dumps({"at": now.isoformat(), "accepted": accepted,
                                         "proposed": len(seeds)}) + "\n", encoding="utf-8")
    model = next((p.model_version for p in proposer.proposals), director.model)
    director._log(what="seed_terms", ok=True, fallback=None, model=model,
                  proposed=len(seeds), accepted=accepted, dry_run=dry_run,
                  seconds=round(time.monotonic() - began, 1))
    return {"dry_run": dry_run, "observations": len(lineage), "proposed": len(seeds),
            "accepted": accepted, "review": proposer.review, "seeds": seeds}
