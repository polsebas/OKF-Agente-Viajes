"""Procesos de mantenimiento deterministas, invocados por el scheduler.

Ningun tool de este modulo se expone al agente Agno. `apply_tag_rewrite`
vive exclusivamente aca: es codigo determinista (edicion de YAML), nunca una
completion de LLM, y solo corre tras aprobacion humana explicita del plan.
"""

import logging
import uuid
from datetime import datetime, timezone
from pathlib import Path

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from core.config import (
    get_judge_model,
    get_tag_similarity_threshold,
    get_vault_root,
)
from core.maintenance_report import write_maintenance_report
from core.validation_engine import build_default_engine
from schemas.okf_concept import OKFConcept
from schemas.tag_taxonomy import TagMergeCandidate, TagMergePlan, TagTaxonomy
from schemas.validation import ValidationResult
from tools.okf_adapter import parse_bundle
from tools.tag_taxonomy import find_candidate_synonyms, load_taxonomy, resolve_tag

logger = logging.getLogger("okf_travel_agent.maintenance_cron")

PENDING_MERGES_DIRNAME = ".okf_meta/pending_merges"
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
_DEFAULT_TAXONOMY_SNAPSHOT = (
    "skills/tag-taxonomy-conventions/references/taxonomy-snapshot.md"
)
_CANONICALIZATION_WEEKDAY = 6  # domingo (datetime.weekday: lunes=0)


# ---------------------------------------------------------------------------
# Job 1: scan de integridad. 100% deterministico, cero llamadas a LLM.
# ---------------------------------------------------------------------------


def run_integrity_scan(bundle_root: str | None = None) -> ValidationResult:
    """Full deterministic scan. No LLM calls. Runs nightly."""
    bundle_root = bundle_root or get_vault_root()
    concepts = parse_bundle(bundle_root)
    known_tags = _known_tags(concepts)
    engine = build_default_engine(known_tags=known_tags)
    result = engine.validate_bundle(concepts)

    error_count = sum(1 for issue in result.issues if issue.severity.value == "error")
    warning_count = len(result.issues) - error_count
    logger.info(
        "Integrity scan sobre %s: %s concepts, %s errores, %s warnings, passed=%s",
        bundle_root,
        len(concepts),
        error_count,
        warning_count,
        result.passed,
    )
    for issue in result.issues:
        logger.warning("[%s] %s (%s): %s", issue.severity.value, issue.concept_id, issue.rule_name, issue.message)
    return result


def _known_tags(bundle: dict[str, OKFConcept]) -> set[str]:
    taxonomy = load_taxonomy(bundle)
    known = set(taxonomy.entries.keys())
    for entry in taxonomy.entries.values():
        known.update(entry.aliases)
    return known


# ---------------------------------------------------------------------------
# Job 2: canonicalizacion de tags — solo propone, nunca aplica.
# ---------------------------------------------------------------------------


def _plans_dir(bundle_root: str) -> Path:
    return Path(bundle_root) / PENDING_MERGES_DIRNAME


def _load_plan(bundle_root: str, plan_id: str) -> TagMergePlan:
    plan_path = _plans_dir(bundle_root) / f"{plan_id}.json"
    return TagMergePlan.model_validate_json(plan_path.read_text(encoding="utf-8"))


def _load_all_plans(bundle_root: str) -> list[TagMergePlan]:
    plans_path = _plans_dir(bundle_root)
    if not plans_path.exists():
        return []
    plans = []
    for plan_path in sorted(plans_path.glob("*.json")):
        plans.append(TagMergePlan.model_validate_json(plan_path.read_text(encoding="utf-8")))
    return plans


def _count_pending_plans(bundle_root: str) -> int:
    return sum(1 for plan in _load_all_plans(bundle_root) if plan.status == "pending")


def _persist_plan(vault_root: str, plan: TagMergePlan) -> None:
    plans_dir = _plans_dir(vault_root)
    plans_dir.mkdir(parents=True, exist_ok=True)
    (plans_dir / f"{plan.plan_id}.json").write_text(plan.model_dump_json(indent=2), encoding="utf-8")


def _tags_in_use(bundle: dict[str, OKFConcept]) -> set[str]:
    used = set()
    for concept in bundle.values():
        used.update(concept.tags)
    return used


def _concept_ids_with_tag(bundle: dict[str, OKFConcept], tag: str) -> list[str]:
    return [concept_id for concept_id, concept in bundle.items() if tag in concept.tags]


def _alias_resolution_candidates(bundle, taxonomy) -> list[TagMergeCandidate]:
    """Tags que ya son un alias CONOCIDO de un canonico en la taxonomia, pero
    que todavia estan escritos en su forma no-canonica en algun archivo. No
    hace falta un LLM ni embeddings para esto — resolve_tag() ya lo resuelve
    de forma determinista."""
    candidates = []
    for tag in sorted(_tags_in_use(bundle)):
        canonical = resolve_tag(tag, taxonomy)
        if canonical != tag:
            candidates.append(
                TagMergeCandidate(
                    proposed_canonical=canonical,
                    tags_to_merge=[tag],
                    similarity_score=1.0,
                    affected_concept_ids=_concept_ids_with_tag(bundle, tag),
                    rationale=f"'{tag}' ya es un alias conocido de '{canonical}' en la taxonomia.",
                )
            )
    return candidates


def _unresolved_tags(bundle, taxonomy) -> list[str]:
    """Tags que ni son canonicos ni son alias conocidos de nada — candidatos
    a que el pipeline de embeddings los compare contra los canonicos."""
    known_canonicals = set(taxonomy.entries.keys())
    unresolved = []
    for tag in sorted(_tags_in_use(bundle)):
        if tag in known_canonicals:
            continue
        if resolve_tag(tag, taxonomy) != tag:
            continue  # ya es un alias conocido, lo cubre _alias_resolution_candidates
        unresolved.append(tag)
    return unresolved


def _embedding_candidates(bundle, taxonomy, threshold: float) -> list[TagMergeCandidate]:
    unresolved = _unresolved_tags(bundle, taxonomy)
    if not unresolved:
        return []
    candidates = find_candidate_synonyms(unresolved, taxonomy, threshold=threshold)
    for candidate in candidates:
        affected: set[str] = set()
        for tag in candidate.tags_to_merge:
            affected.update(_concept_ids_with_tag(bundle, tag))
        candidate.affected_concept_ids = sorted(affected)
    return candidates


def _judge_candidates(candidates: list[TagMergeCandidate]) -> list[TagMergeCandidate]:
    """Unico punto donde un LLM toca el pipeline de tags: una llamada
    acotada (temp 0.0, sin historial, single input/output) que solo llena
    `rationale` en lenguaje llano y puede rechazar un candidato bajandole el
    similarity_score a 0. Nunca escribe archivos por su cuenta."""
    from agno.agent import Agent
    from pydantic import BaseModel

    class TagMergeJudgment(BaseModel):
        approved: bool
        rationale: str

    judge = Agent(
        model=get_judge_model(),
        instructions=(
            "Te doy un candidato de fusion de tags de un itinerario de viaje: "
            "los tags a fusionar y el tag canonico propuesto. Decidi si tiene "
            "sentido semantico fusionarlos y escribi una razon breve, en "
            "lenguaje llano, sin inventar hechos del itinerario que no te "
            "di. No tenes historial de conversacion ni tools."
        ),
        output_schema=TagMergeJudgment,
        add_history_to_context=False,
    )

    judged = []
    for candidate in candidates:
        prompt = (
            f"Tags a fusionar: {candidate.tags_to_merge}. "
            f"Canonico propuesto: '{candidate.proposed_canonical}'. "
            f"Similitud coseno medida: {candidate.similarity_score:.3f}."
        )
        try:
            response = judge.run(prompt)
            judgment: TagMergeJudgment = response.content
            candidate.rationale = judgment.rationale
            if not judgment.approved:
                candidate.similarity_score = 0.0
        except Exception as exc:  # sin credenciales/red disponibles: no bloquea el pipeline
            logger.warning("Pase de juez LLM omitido para %s: %s", candidate.tags_to_merge, exc)
        judged.append(candidate)
    return judged


def run_tag_canonicalization(
    bundle_root: str | None = None,
    use_judge: bool = False,
) -> list[TagMergePlan]:
    """
    Always PROPOSES only. Never applies. Writes TagMergePlan objects with
    status='pending' to .okf_meta/pending_merges/. Returns the plans created
    this run, for the report.
    """
    bundle_root = bundle_root or get_vault_root()

    bundle = parse_bundle(bundle_root)
    taxonomy = load_taxonomy(bundle)

    candidates = _alias_resolution_candidates(bundle, taxonomy)
    candidates += _embedding_candidates(bundle, taxonomy, threshold=get_tag_similarity_threshold())

    if use_judge and candidates:
        candidates = _judge_candidates(candidates)

    actionable = [c for c in candidates if c.similarity_score > 0.0]
    if not actionable:
        return []

    plan = TagMergePlan(
        plan_id=str(uuid.uuid4()),
        created_at=datetime.now(timezone.utc).isoformat(),
        candidates=actionable,
        status="pending",
    )
    _persist_plan(bundle_root, plan)
    return [plan]


# ---------------------------------------------------------------------------
# apply_tag_rewrite: NUNCA se expone como tool de Agno. Codigo puramente
# determinista, invocado solo desde apply_approved_plans tras aprobacion humana.
# ---------------------------------------------------------------------------


def regenerate_taxonomy_snapshot(
    taxonomy: TagTaxonomy,
    output_path: str = _DEFAULT_TAXONOMY_SNAPSHOT,
) -> None:
    """
    Pure deterministic serialization of TagTaxonomy -> the markdown reference
    file consumed by the tag-taxonomy-conventions runtime skill.
    Called only from apply_tag_rewrite's success path. Never called from
    agent-facing code — the running agent reads this file, it does not write it.
    """
    lines = ["<!-- AUTO-GENERATED by core/maintenance_cron.py — do not edit by hand -->"]
    for entry in taxonomy.entries.values():
        lines.append(f"## {entry.canonical}")
        lines.append(f"canonical: {entry.canonical}")
        lines.append(f"aliases: [{', '.join(entry.aliases)}]")
        lines.append(f"children: [{', '.join(entry.children)}]")
        lines.append("")
    path = Path(output_path)
    if not path.is_absolute():
        path = _PROJECT_ROOT / path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")


def _open_bundle_repo(bundle_root: str):
    """Abre el repo del vault. Si no existe, lo inicializa.

    `Repo(path)` no busca en directorios padre. Un vault Obsidian plano, o
    `fixtures/sample_vault` adentro del repo del proyecto, no tiene `.git`
    propio y `Repo(bundle_root)` lanza InvalidGitRepositoryError. `_git_commit`
    ya inicializa en ese caso; esta funcion es la misma red de seguridad para
    el revert, que solo corre si la validacion posterior fallo.
    """
    from git import Repo
    from git.exc import InvalidGitRepositoryError, NoSuchPathError

    try:
        return Repo(bundle_root)
    except (InvalidGitRepositoryError, NoSuchPathError):
        return Repo.init(bundle_root)


def _concept_file_path(bundle_root: str, concept_id: str) -> Path:
    return Path(bundle_root) / f"{concept_id}.md"


def _snapshot_concept_files(bundle_root: str, concept_ids: list[str]) -> dict[str, bytes | None]:
    snapshots: dict[str, bytes | None] = {}
    for concept_id in concept_ids:
        path = _concept_file_path(bundle_root, concept_id)
        snapshots[concept_id] = path.read_bytes() if path.exists() else None
    return snapshots


def _restore_concept_files(bundle_root: str, snapshots: dict[str, bytes | None]) -> None:
    """Vuelve atras solo los concepts de este plan.

    No toca el resto del working tree: un cambio previo sin commitear en
    otro archivo queda como estaba.
    """
    for concept_id, payload in snapshots.items():
        path = _concept_file_path(bundle_root, concept_id)
        try:
            if payload is None:
                if path.exists():
                    path.unlink()
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(payload)
        except Exception:
            logger.exception("No se pudo restaurar %s tras un fallo de escritura", path)


def _revert_in_progress(repo) -> bool:
    return (Path(repo.git_dir) / "REVERT_HEAD").exists()


def _abort_partial_revert(repo) -> None:
    if not _revert_in_progress(repo):
        return
    try:
        repo.git.revert("--abort")
    except Exception:
        logger.exception(
            "git revert --abort fallo en %s; el repo puede seguir a mitad de un revert",
            repo.working_tree_dir,
        )


def _revert_invalid_rewrite(bundle_root: str) -> None:
    """Revierte el commit del rewrite invalido.

    No revierte el commit inicial: en un vault recien inicializado ese
    commit contiene el arbol entero y `git revert` lo borraria. Si el
    revert falla a medias, se aborta para no dejar REVERT_HEAD sin diagnostico.
    """
    from git.exc import GitCommandError

    repo = _open_bundle_repo(bundle_root)
    if not repo.head.is_valid() or not repo.head.commit.parents:
        raise RuntimeError(
            "No se puede revertir el rewrite sin un commit padre: "
            "revertir el commit inicial borraria el vault."
        )
    try:
        repo.git.revert("--no-edit", "HEAD")
    except GitCommandError as exc:
        git_error = (exc.stderr or str(exc)).strip()
        logger.exception("git revert fallo en %s (status=%s): %s", bundle_root, exc.status, git_error)
        if _revert_in_progress(repo):
            _abort_partial_revert(repo)
            if _revert_in_progress(repo):
                detail = "el revert en curso no se pudo abortar"
            else:
                detail = "el revert en curso fue abortado"
        else:
            detail = "no quedo un revert en curso"
        raise RuntimeError(f"git revert --no-edit HEAD fallo; {detail}: {git_error}") from exc


def _apply_tag_rewrite(
    bundle_root: str,
    plan: TagMergePlan,
    snapshot_path: str = _DEFAULT_TAXONOMY_SNAPSHOT,
) -> ValidationResult:
    """Aplica un plan aprobado.

    ``ValidationResult`` describe el bundle, no el plan: ``passed=True``
    con status ``failed`` significa que no se escribieron concepts y el
    vault sigue valido. El resultado del merge esta en ``plan.status``.

    Salidas sin escribir concepts:

    - Sin candidatos accionables (similarity <= 0, o el plan no trae tags).
      Status ``failed``, sin snapshot ni commit. No hay nada que aplicar.
    - Hay tags para reescribir pero ningun concept del vault los tiene.
      El estado pedido ya esta en disco: status ``applied``, sin snapshot
      ni commit.
    """
    from tools.okf_adapter import _git_commit, _write_concept_file, invalidate_bundle_cache

    bundle = parse_bundle(bundle_root)
    tag_rewrite_map: dict[str, str] = {}
    for candidate in plan.candidates:
        if candidate.similarity_score <= 0.0:
            continue  # el juez lo rechazo
        for tag in candidate.tags_to_merge:
            tag_rewrite_map[tag] = candidate.proposed_canonical

    if not tag_rewrite_map:
        # Nada accionable: no es un apply exitoso. El bundle no se toco.
        plan.status = "failed"
        plan.failure_reason = "El plan no tiene candidatos accionables para reescribir."
        _persist_plan(bundle_root, plan)
        return ValidationResult(passed=True, issues=[])

    pending_writes: list[tuple[str, OKFConcept]] = []
    for concept_id, concept in bundle.items():
        if not any(tag in tag_rewrite_map for tag in concept.tags):
            continue
        new_tags = sorted({tag_rewrite_map.get(tag, tag) for tag in concept.tags})
        pending_writes.append((concept_id, concept.model_copy(update={"tags": new_tags})))

    if not pending_writes:
        # El rewrite ya no matchea ningun archivo: no hay diff que commitear.
        plan.status = "applied"
        plan.failure_reason = None
        _persist_plan(bundle_root, plan)
        return ValidationResult(passed=True, issues=[])

    # Sin `.git` propio no hay commit padre. `_git_commit` inicializa el repo
    # con el arbol actual (antes de reescribir) para que un fallo de
    # validacion pueda revertir solo el rewrite.
    if not (Path(bundle_root) / ".git").exists():
        _git_commit(bundle_root, "maintenance: baseline before tag rewrite")

    snapshots = _snapshot_concept_files(
        bundle_root, [concept_id for concept_id, _updated in pending_writes]
    )
    touched_concept_ids = []
    for concept_id, updated in pending_writes:
        bundle[concept_id] = updated
        try:
            _write_concept_file(bundle_root, updated)
        except Exception as exc:
            # A mitad de camino el working tree no puede quedar con solo
            # algunos concepts reescritos, ni pisar cambios previos de esos
            # mismos archivos. El resto del repo no se toca.
            logger.exception(
                "apply_tag_rewrite fallo al escribir %s; se restauran los concepts del plan",
                concept_id,
            )
            _restore_concept_files(bundle_root, snapshots)
            invalidate_bundle_cache()
            raise OSError(
                f"No se pudo escribir '{concept_id}': {exc}. Se restauraron los archivos de este plan."
            ) from exc
        touched_concept_ids.append(concept_id)

    engine = build_default_engine(known_tags=_known_tags(bundle))
    result = engine.validate_bundle(bundle)

    commit_message = f"agent: apply_tag_rewrite on {len(touched_concept_ids)} concepts"

    if not result.passed:
        logger.error(
            "apply_tag_rewrite dejo el bundle invalido, revirtiendo commit: %s", result.issues
        )
        issue_count = len(result.issues)
        try:
            _git_commit(bundle_root, commit_message)
        except Exception as exc:
            logger.exception(
                "apply_tag_rewrite no pudo commitear el rewrite invalido del plan %s",
                plan.plan_id,
            )
            plan.status = "failed"
            plan.failure_reason = (
                f"Validacion post-rewrite fallo con {issue_count} issue(s); "
                f"no se pudo commitear el rewrite para revertirlo: {type(exc).__name__}: {exc}"
            )
            invalidate_bundle_cache()
            _persist_plan(bundle_root, plan)
            return result
        try:
            _revert_invalid_rewrite(bundle_root)
        except Exception as exc:
            logger.exception("apply_tag_rewrite no pudo revertir el plan %s", plan.plan_id)
            plan.status = "failed"
            plan.failure_reason = (
                f"Validacion post-rewrite fallo con {issue_count} issue(s); "
                f"revert incompleto: {type(exc).__name__}: {exc}"
            )
            invalidate_bundle_cache()
            _persist_plan(bundle_root, plan)
            return result
        plan.status = "failed"
        plan.failure_reason = (
            f"Validacion post-rewrite fallo con {issue_count} issue(s); commit revertido."
        )
    else:
        # Solo tras validate_bundle OK: regenera el snapshot del skill y
        # committea junto con los cambios de contenido (si el path cae
        # dentro del vault, git add -A lo incluye en el mismo commit).
        regenerate_taxonomy_snapshot(load_taxonomy(bundle), output_path=snapshot_path)
        _git_commit(bundle_root, commit_message)
        plan.status = "applied"
        plan.failure_reason = None

    invalidate_bundle_cache()
    _persist_plan(bundle_root, plan)
    return result


def apply_approved_plans(
    bundle_root: str | None = None,
    snapshot_path: str = _DEFAULT_TAXONOMY_SNAPSHOT,
) -> list[TagMergePlan]:
    """
    Scans .okf_meta/pending_merges/*.json for status == 'approved' only.
    For each: applies the rewrite (deterministic code, same as
    apply_tag_rewrite from the base prompt), re-validates the bundle,
    commits to git, sets status -> 'applied' on success or 'failed' with a
    reason on failure (kept, not deleted). An unexpected exception on one
    plan is recorded as status 'failed' and does not abort the remaining
    plans. Plans still 'pending' are left untouched — this function never
    applies anything a human hasn't explicitly approved.
    Returns the list of plans it acted on, for the report.
    """
    bundle_root = bundle_root or get_vault_root()
    acted_on: list[TagMergePlan] = []

    for plan in _load_all_plans(bundle_root):
        if plan.status != "approved":
            continue
        try:
            _apply_tag_rewrite(bundle_root, plan, snapshot_path=snapshot_path)
        except Exception as exc:
            # Un plan roto no puede abortar el resto ni dejar el estado en
            # "approved": si no, el cron nocturno reintenta los mismos archivos.
            logger.exception("apply_approved_plans fallo aplicando el plan %s", plan.plan_id)
            plan.status = "failed"
            plan.failure_reason = f"{type(exc).__name__}: {exc}"
            _persist_plan(bundle_root, plan)
        acted_on.append(_load_plan(bundle_root, plan.plan_id))

    return acted_on


# ---------------------------------------------------------------------------
# Orchestrador nocturno + scheduling unico.
# ---------------------------------------------------------------------------


def run_nightly_maintenance(bundle_root: str | None = None) -> None:
    """
    The single scheduled entrypoint. Orchestrates:
      1. run_integrity_scan() — every night
      2. run_tag_canonicalization() — only on the scheduled weekly day
      3. apply_approved_plans() — every night (cheap no-op if nothing approved)
    Then calls write_maintenance_report() ONCE with the combined results.
    A plan that fails is marked failed and logged; it does not skip the report.
    """
    bundle_root = bundle_root or get_vault_root()

    integrity_result = run_integrity_scan(bundle_root)

    new_candidates: list[TagMergePlan] = []
    if datetime.now(timezone.utc).weekday() == _CANONICALIZATION_WEEKDAY:
        new_candidates = run_tag_canonicalization(bundle_root)

    try:
        applied_plans = apply_approved_plans(bundle_root)
    except Exception as exc:
        logger.exception("apply_approved_plans interrumpio el mantenimiento nocturno: %s", exc)
        applied_plans = []

    for plan in applied_plans:
        if plan.status == "failed":
            logger.error(
                "Mantenimiento nocturno: el plan %s quedo failed: %s",
                plan.plan_id,
                plan.failure_reason,
            )

    pending_count = _count_pending_plans(bundle_root)

    write_maintenance_report(
        integrity_result=integrity_result,
        new_candidates=new_candidates,
        applied_plans=applied_plans,
        pending_count=pending_count,
        bundle_root=bundle_root,
    )


def start_scheduler(bundle_root: str | None = None) -> BackgroundScheduler:
    bundle_root = bundle_root or get_vault_root()
    scheduler = BackgroundScheduler()
    scheduler.add_job(
        run_nightly_maintenance,
        CronTrigger(hour=3, minute=0),
        args=[bundle_root],
        id="okf_nightly_maintenance",
        replace_existing=True,
    )
    scheduler.start()
    return scheduler
