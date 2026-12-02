"""Merge de tags aprobado sobre un vault que no es un repo git."""

import logging
import shutil
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch

import pytest
from git import Repo

from core.maintenance_cron import (
    _apply_tag_rewrite,
    _open_bundle_repo,
    _revert_invalid_rewrite,
    apply_approved_plans,
    run_nightly_maintenance,
)
from schemas.tag_taxonomy import TagMergeCandidate, TagMergePlan
from schemas.validation import ValidationIssue, ValidationResult, ValidationSeverity
from tests.conftest import FIXTURE_VAULT
from tools.okf_adapter import _git_commit, parse_bundle


def _jp_candidate() -> TagMergeCandidate:
    return TagMergeCandidate(
        proposed_canonical="japon",
        tags_to_merge=["jp"],
        similarity_score=1.0,
        affected_concept_ids=["dias/dia-02-tokio"],
        rationale="'jp' ya es un alias conocido de 'japon' en la taxonomia.",
    )


def _write_plan(vault_root, plan: TagMergePlan) -> None:
    plans_dir = vault_root / ".okf_meta" / "pending_merges"
    plans_dir.mkdir(parents=True, exist_ok=True)
    (plans_dir / f"{plan.plan_id}.json").write_text(plan.model_dump_json(indent=2), encoding="utf-8")


def _approved_plan(plan_id: str) -> TagMergePlan:
    return TagMergePlan(
        plan_id=plan_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        candidates=[_jp_candidate()],
        status="approved",
    )


class _FailingEngine:
    def validate_bundle(self, bundle):
        return ValidationResult(
            passed=False,
            issues=[
                ValidationIssue(
                    rule_name="links_resolve",
                    severity=ValidationSeverity.ERROR,
                    concept_id="dias/dia-02-tokio",
                    message="link roto a proposito",
                )
            ],
        )


@pytest.fixture
def non_git_vault(tmp_path, monkeypatch):
    """Copia del fixture sin `git init`: el vault no tiene `.git` propio."""
    dest = tmp_path / "vault"
    shutil.copytree(FIXTURE_VAULT, dest)
    assert not (dest / ".git").exists()

    monkeypatch.setenv("OKF_VAULT_ROOT", str(dest))
    from tools import okf_adapter

    okf_adapter.invalidate_bundle_cache()
    yield dest
    okf_adapter.invalidate_bundle_cache()


def test_open_bundle_repo_initializes_plain_directory(tmp_path):
    vault = tmp_path / "plain"
    vault.mkdir()

    repo = _open_bundle_repo(str(vault))

    assert (vault / ".git").exists()
    assert repo.working_tree_dir == str(vault)


def test_revert_invalid_rewrite_refuses_to_wipe_root_commit(tmp_path):
    vault = tmp_path / "plain"
    vault.mkdir()
    (vault / "keep.md").write_text("hola\n", encoding="utf-8")
    _git_commit(str(vault), "inicial")

    with pytest.raises(RuntimeError, match="commit padre"):
        _revert_invalid_rewrite(str(vault))

    assert (vault / "keep.md").read_text(encoding="utf-8") == "hola\n"


def test_apply_approved_plan_on_non_git_vault_rewrites_and_commits(non_git_vault, tmp_path):
    _write_plan(non_git_vault, _approved_plan("plan-non-git"))
    snapshot_path = tmp_path / "taxonomy-snapshot.md"

    acted_on = apply_approved_plans(str(non_git_vault), snapshot_path=str(snapshot_path))

    assert [plan.plan_id for plan in acted_on] == ["plan-non-git"]
    assert acted_on[0].status == "applied"
    assert acted_on[0].failure_reason is None

    after = parse_bundle(str(non_git_vault))
    assert after["dias/dia-02-tokio"].tags == ["japon", "tokio"]
    assert snapshot_path.exists()

    repo = Repo(non_git_vault)
    messages = [commit.message.strip() for commit in repo.iter_commits()]
    assert any(message.startswith("agent: apply_tag_rewrite on ") for message in messages)
    assert any("baseline before tag rewrite" in message for message in messages)


def test_failed_validation_on_non_git_vault_reverts_without_wiping(non_git_vault, monkeypatch):
    _write_plan(non_git_vault, _approved_plan("plan-invalid"))
    monkeypatch.setattr(
        "core.maintenance_cron.build_default_engine",
        lambda known_tags=None: _FailingEngine(),
    )

    acted_on = apply_approved_plans(str(non_git_vault))

    assert len(acted_on) == 1
    assert acted_on[0].status == "failed"
    assert acted_on[0].failure_reason == (
        "Validacion post-rewrite fallo con 1 issue(s); commit revertido."
    )

    after = parse_bundle(str(non_git_vault))
    assert after["dias/dia-02-tokio"].tags == ["jp", "tokio"]
    assert (non_git_vault / "index.md").exists()
    assert (non_git_vault / "dias" / "dia-02-tokio.md").exists()
    assert (non_git_vault / ".git").exists()

    head = Repo(non_git_vault).head.commit
    assert head.message.startswith('Revert "agent: apply_tag_rewrite on ')


def test_failing_plan_does_not_abort_other_plans_or_nightly_report(non_git_vault, monkeypatch, caplog):
    _write_plan(non_git_vault, _approved_plan("plan-falla"))
    _write_plan(non_git_vault, _approved_plan("plan-ok"))

    def _apply(bundle_root, plan, snapshot_path):
        if plan.plan_id == "plan-falla":
            raise RuntimeError("fallo forzado del plan")
        return _apply_tag_rewrite(bundle_root, plan, snapshot_path=snapshot_path)

    monkeypatch.setattr("core.maintenance_cron._apply_tag_rewrite", _apply)
    monkeypatch.setattr(
        "core.maintenance_cron.regenerate_taxonomy_snapshot",
        lambda taxonomy, output_path=None: None,
    )

    monday = datetime(2026, 7, 13, 3, 0, tzinfo=timezone.utc)
    with caplog.at_level(logging.ERROR):
        with patch("core.maintenance_cron.datetime") as mock_dt:
            mock_dt.now.return_value = monday
            mock_dt.side_effect = lambda *args, **kwargs: datetime(*args, **kwargs)
            run_nightly_maintenance(str(non_git_vault))

    failed = TagMergePlan.model_validate_json(
        (non_git_vault / ".okf_meta" / "pending_merges" / "plan-falla.json").read_text(encoding="utf-8")
    )
    applied = TagMergePlan.model_validate_json(
        (non_git_vault / ".okf_meta" / "pending_merges" / "plan-ok.json").read_text(encoding="utf-8")
    )
    assert failed.status == "failed"
    assert failed.failure_reason == "RuntimeError: fallo forzado del plan"
    assert applied.status == "applied"

    after = parse_bundle(str(non_git_vault))
    assert after["dias/dia-02-tokio"].tags == ["japon", "tokio"]

    report = (non_git_vault / "_meta" / "maintenance-report.md").read_text(encoding="utf-8")
    assert "plan-falla" in report
    assert "plan-ok" in report
    assert "Mantenimiento nocturno: el plan plan-falla quedo failed" in caplog.text


def _plan(plan_id: str, candidate: TagMergeCandidate) -> TagMergePlan:
    return TagMergePlan(
        plan_id=plan_id,
        created_at=datetime.now(timezone.utc).isoformat(),
        candidates=[candidate],
        status="approved",
    )


def test_plan_without_actionable_candidates_fails_without_touching_vault(temp_vault, tmp_path):
    """similarity <= 0: no hay rewrite. Status failed, bundle intacto, sin commit."""
    rejected = TagMergeCandidate(
        proposed_canonical="japon",
        tags_to_merge=["jp"],
        similarity_score=0.0,
        affected_concept_ids=["dias/dia-02-tokio"],
        rationale="el juez lo rechazo",
    )
    _write_plan(temp_vault, _plan("plan-sin-accion", rejected))
    day = temp_vault / "dias" / "dia-02-tokio.md"
    before = day.read_bytes()
    head = Repo(temp_vault).head.commit.hexsha
    snapshot = tmp_path / "taxonomy-snapshot.md"

    result = _apply_tag_rewrite(str(temp_vault), _plan("plan-sin-accion", rejected), snapshot_path=str(snapshot))

    assert result.passed is True
    assert result.issues == []
    stored = TagMergePlan.model_validate_json(
        (temp_vault / ".okf_meta" / "pending_merges" / "plan-sin-accion.json").read_text(encoding="utf-8")
    )
    assert stored.status == "failed"
    assert stored.failure_reason == "El plan no tiene candidatos accionables para reescribir."
    assert day.read_bytes() == before
    assert Repo(temp_vault).head.commit.hexsha == head
    assert not snapshot.exists()


def test_approved_plan_with_no_matching_concepts_is_applied_without_commit(temp_vault, tmp_path):
    """Hay mapa de rewrite, pero ningun concept tiene el tag. Status applied, sin commit."""
    missing = TagMergeCandidate(
        proposed_canonical="japon",
        tags_to_merge=["tag-que-no-esta"],
        similarity_score=1.0,
        affected_concept_ids=[],
        rationale="el tag no aparece en el vault",
    )
    _write_plan(temp_vault, _plan("plan-sin-match", missing))
    day = temp_vault / "dias" / "dia-02-tokio.md"
    before = day.read_bytes()
    head = Repo(temp_vault).head.commit.hexsha
    snapshot = tmp_path / "taxonomy-snapshot.md"

    result = _apply_tag_rewrite(str(temp_vault), _plan("plan-sin-match", missing), snapshot_path=str(snapshot))

    assert result.passed is True
    assert result.issues == []
    stored = TagMergePlan.model_validate_json(
        (temp_vault / ".okf_meta" / "pending_merges" / "plan-sin-match.json").read_text(encoding="utf-8")
    )
    assert stored.status == "applied"
    assert stored.failure_reason is None
    assert day.read_bytes() == before
    assert Repo(temp_vault).head.commit.hexsha == head
    assert not snapshot.exists()


def test_write_error_on_dirty_git_vault_restores_files_and_skips_next_run(temp_vault, monkeypatch):
    index = temp_vault / "index.md"
    day = temp_vault / "dias" / "dia-01-tokio.md"
    index.write_text(index.read_text(encoding="utf-8") + "\nNOTA-SUCIA\n", encoding="utf-8")
    day.write_text(day.read_text(encoding="utf-8") + "\nNOTA-EN-DIA\n", encoding="utf-8")
    watched = [
        "index.md",
        "dias/dia-01-tokio.md",
        "dias/dia-02-tokio.md",
        "alojamientos/hotel-shibuya.md",
    ]
    expected = {rel: (temp_vault / rel).read_bytes() for rel in watched}
    head = Repo(temp_vault).head.commit.hexsha

    candidate = TagMergeCandidate(
        proposed_canonical="tokyo",
        tags_to_merge=["tokio"],
        similarity_score=1.0,
        affected_concept_ids=[
            "dias/dia-01-tokio",
            "dias/dia-02-tokio",
            "alojamientos/hotel-shibuya",
        ],
        rationale="falla a mitad de la escritura",
    )
    _write_plan(temp_vault, _plan("plan-escritura", candidate))

    from tools.okf_adapter import _write_concept_file as real_write

    def flaky(vault_root, concept):
        if concept.concept_id == "alojamientos/hotel-shibuya":
            real_write(vault_root, concept)
            raise OSError("disco lleno")
        return real_write(vault_root, concept)

    monkeypatch.setattr("tools.okf_adapter._write_concept_file", flaky)

    acted_on = apply_approved_plans(str(temp_vault))

    assert len(acted_on) == 1
    assert acted_on[0].status == "failed"
    assert "alojamientos/hotel-shibuya" in acted_on[0].failure_reason
    assert "disco lleno" in acted_on[0].failure_reason
    assert "Se restauraron los archivos de este plan." in acted_on[0].failure_reason
    for rel, payload in expected.items():
        assert (temp_vault / rel).read_bytes() == payload

    repo = Repo(temp_vault)
    assert repo.head.commit.hexsha == head
    status = repo.git.status("--porcelain")
    assert "index.md" in status
    assert "dia-01-tokio.md" in status
    assert "hotel-shibuya.md" not in status

    assert apply_approved_plans(str(temp_vault)) == []
    assert index.read_bytes() == expected["index.md"]
    assert repo.head.commit.hexsha == head


def test_failed_validation_records_revert_error_and_aborts(temp_vault, monkeypatch, caplog):
    _write_plan(temp_vault, _approved_plan("plan-revert"))
    monkeypatch.setattr(
        "core.maintenance_cron.build_default_engine",
        lambda known_tags=None: _FailingEngine(),
    )
    real_open = _open_bundle_repo

    def open_and_arm(bundle_root):
        repo = real_open(bundle_root)

        class _Git:
            def __getattr__(self, name):
                return getattr(repo.git, name)

            def revert(self, *args, **kwargs):
                if args and args[0] == "--abort":
                    return repo.git.revert(*args, **kwargs)
                scratch = Path(repo.working_tree_dir) / "_revert_conflict.md"
                scratch.write_text("base\n", encoding="utf-8")
                repo.git.add(A=True)
                repo.git.commit("-m", "conflict-base")
                scratch.write_text("medio\n", encoding="utf-8")
                repo.git.add(A=True)
                repo.git.commit("-m", "conflict-mid")
                mid = repo.head.commit.hexsha
                scratch.write_text("derecha\n", encoding="utf-8")
                repo.git.add(A=True)
                repo.git.commit("-m", "conflict-right")
                return repo.git.revert("--no-edit", mid)

        class _Repo:
            def __getattr__(self, name):
                return getattr(repo, name)

            @property
            def git(self):
                return _Git()

        return _Repo()

    monkeypatch.setattr("core.maintenance_cron._open_bundle_repo", open_and_arm)

    with caplog.at_level(logging.ERROR):
        acted_on = apply_approved_plans(str(temp_vault))

    assert len(acted_on) == 1
    assert acted_on[0].status == "failed"
    reason = acted_on[0].failure_reason or ""
    assert reason.startswith("Validacion post-rewrite fallo con 1 issue(s); revert incompleto:")
    assert "fue abortado" in reason
    repo = Repo(temp_vault)
    assert not (Path(repo.git_dir) / "REVERT_HEAD").exists()
    assert "git revert fallo" in caplog.text
    assert apply_approved_plans(str(temp_vault)) == []
