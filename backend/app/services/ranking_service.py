import functools
from collections.abc import Callable

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.orm import Session, aliased

from app.models import Category, Model, Prompt, Response, Vote
from app.prompt_versions import active_prompt_ids
from app.ranking.confidence import assess_confidence, eligible_models
from app.ranking.ranking import compute_ranking


def _cache_by_max_ids(
    fn: Callable[[Session, str | None], dict],
) -> Callable[[Session, str | None], dict]:
    """Cacheja la resposta per `category_code` mentre no canviïn les dades base.

    `assess_confidence` fa ~1000 ajustos BT per crida (~5 s) i l'endpoint és
    públic. La clau d'invalidació és el màxim `id` de vots, prompts i respostes:
    les seqüències de Postgres no retrocedeixen, així que qualsevol inserció
    a qualsevol d'aquestes taules força el recàlcul. Cal incloure prompts i
    respostes perquè `active_prompt_ids` en depèn. A això s'hi afegeix la data de
    darrera modificació de les respostes i dels prompts, que canvia en exclourer una
    resposta del rànquing o en desactivar un prompt.
    """
    cache: dict[str | None, tuple[tuple, dict]] = {}

    @functools.wraps(fn)
    def wrapper(db: Session, category_code: str | None) -> dict:
        invalidator = (
            db.scalar(select(func.max(Vote.id))) or 0,
            db.scalar(select(func.max(Prompt.id))) or 0,
            db.scalar(select(func.max(Response.id))) or 0,
            # Activar o excloure una resposta no canvia cap id: es detecta per la data.
            db.scalar(select(func.max(Response.updated_at))),
            db.scalar(select(func.max(Prompt.updated_at))),
        )
        entry = cache.get(category_code)
        if entry is not None and entry[0] == invalidator:
            return entry[1]
        result = fn(db, category_code)
        cache[category_code] = (invalidator, result)
        return result

    return wrapper


def _confidence_response(confidence: dict) -> dict:
    """Adapta les mètriques internes al contracte públic de l'API."""
    return {
        "category_code": confidence["category_code"],
        "best_model": confidence["best_model"],
        "n_prompts": confidence["n_prompts"],
        "n_decisive_votes": confidence["n_decisive_votes"],
        "p_best_is_best": confidence["p_best_is_best"],
        "confidence_interval": (
            {"lo": confidence["ci_lo"], "hi": confidence["ci_hi"]}
            if confidence["ci_lo"] is not None
            else None
        ),
        "is_stable": confidence["is_stable"],
    }


@_cache_by_max_ids
def get_ranking_per_category(db: Session, category_code: str | None) -> dict:
    """
    Obté el ranking per a una categoria o el global.
    Args:
        db: Sessió de base de dades.
        category_code: Codi opcional de la categoria.
    Returns:
        Diccionari amb el ranking demanat.
    """
    response_a = aliased(Response)
    response_b = aliased(Response)
    participants_query = (
        select(func.count(Vote.user_id.distinct()))
        .join(response_a, Vote.response_a_id == response_a.id)
        .join(response_b, Vote.response_b_id == response_b.id)
        .where(
            Vote.prompt_id.in_(active_prompt_ids()),
            response_a.included_in_ranking,
            response_b.included_in_ranking,
        )
    )
    if category_code is not None:
        category = db.scalar(select(Category).where(Category.code == category_code))
        if category is None:
            raise HTTPException(
                status_code=404, detail=f"No existeix la categoria: {category_code}."
            )
        participants_query = participants_query.join(Prompt, Vote.prompt_id == Prompt.id).where(
            Prompt.category_id == category.id
        )

    eligible = eligible_models(db, category_code)
    ranking = compute_ranking(db, category_code, eligible_models=eligible)
    ranking["n_participants"] = db.scalar(participants_query)
    confidence = assess_confidence(db, category_code, eligible_models=eligible)
    ranking["confidence"] = _confidence_response(confidence)
    per_model_ci = confidence["per_model_ci"] or {}
    presentation = {m.id: m for m in db.scalars(select(Model))}
    for item in ranking["ranked_models"]:
        ci = per_model_ci.get(item["model"])
        item["ci_lo"] = ci["lo"] if ci else None
        item["ci_hi"] = ci["hi"] if ci else None
        model = presentation[item["model"]]
        item.update(name=model.name, maker=model.maker, url=model.url)
    if ranking["confidence"]["confidence_interval"] is None:
        ranking["status"] = "insufficient_data"
    elif ranking["confidence"]["is_stable"]:
        ranking["status"] = "stable"
    else:
        ranking["status"] = "provisional"
    return ranking
