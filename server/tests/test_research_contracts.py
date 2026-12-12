"""Shared Python/JSON Schema/TypeScript corpus and domain invariants."""

import copy
import importlib.util
import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from research_workbench import research_contracts as contracts

ROOT = Path(__file__).resolve().parents[2]
FIXTURE = json.loads(
    (Path(__file__).parent / "fixtures/research_contracts_v1.json").read_text("utf-8")
)
MODELS = {model.__name__: model for model in contracts.CONTRACT_MODELS}


def example(name):
    return copy.deepcopy(
        next(case["value"] for case in FIXTURE["cases"] if case["model"] == name and case["valid"])
    )


@pytest.mark.parametrize("case", FIXTURE["cases"], ids=lambda case: case["name"])
def test_shared_fixture(case):
    model = MODELS[case["model"]]
    if case["valid"]:
        # Check both Python input and JSON input: strictness must survive HTTP.
        parsed = model.model_validate(case["value"])
        assert model.model_validate_json(json.dumps(case["value"])) == parsed
    else:
        with pytest.raises(ValidationError):
            model.model_validate(case["value"])
        with pytest.raises(ValidationError):
            model.model_validate_json(json.dumps(case["value"]))


def test_fixture_covers_every_exported_model_and_strictness():
    for name, model in MODELS.items():
        cases = [case for case in FIXTURE["cases"] if case["model"] == name]
        assert any(case["valid"] for case in cases), name
        assert any(not case["valid"] and "extra" in case["name"] for case in cases), name
        assert any(not case["valid"] and "weak type" in case["name"] for case in cases), name
        assert model.model_config["strict"] is True
        assert model.model_config["extra"] == "forbid"


@pytest.mark.parametrize("case", FIXTURE["arxivCases"], ids=lambda case: case["input"])
def test_arxiv_identity(case):
    if case.get("error"):
        with pytest.raises(ValueError):
            contracts.parse_arxiv_id(case["input"])
    else:
        assert contracts.parse_arxiv_id(case["input"]) == (case["id"], case["version"])
        identity = contracts.PaperIdentity.from_arxiv(case["input"])
        assert (identity.arxivId, identity.version) == (case["id"], case["version"])


@pytest.mark.parametrize("case", FIXTURE["prCases"], ids=lambda case: case["input"])
def test_pr_identity(case):
    if case.get("error"):
        with pytest.raises(ValueError):
            contracts.normalize_pr_key(case["input"])
    else:
        assert contracts.normalize_pr_key(case["input"]) == case["key"]


@pytest.mark.parametrize("parser", [contracts.parse_arxiv_id, contracts.normalize_pr_key])
@pytest.mark.parametrize("value", [False, 1, None, "x" * 501])
def test_identity_tools_reject_weak_types_and_unbounded_input(parser, value):
    with pytest.raises(ValueError):
        parser(value)


def test_manifest_digest_is_order_independent_and_does_not_mutate_input():
    manifest = example("ResearchRunMaterialManifest")
    before = copy.deepcopy(manifest)
    digest = contracts.compute_manifest_digest(manifest)
    assert digest == FIXTURE["manifestDigest"]
    assert len(digest) == 64
    assert manifest == before
    manifest["materials"].reverse()
    assert contracts.compute_manifest_digest(manifest) == digest
    manifest = dict(reversed(list(manifest.items())))
    manifest["digest"] = "f" * 64
    manifest["receipts"] = []
    assert contracts.compute_manifest_digest(manifest) == digest
    parsed = contracts.ResearchRunMaterialManifest.model_validate(manifest)
    assert contracts.compute_manifest_digest(parsed) == digest
    assert contracts.compute_manifest_digest(parsed.model_dump()) == digest


@pytest.mark.parametrize(
    "field,value",
    [
        ("ownerId", "owner-2"),
        ("projectId", "p2"),
        ("sessionId", "s2"),
        ("authzVersion", 3),
        ("revision", 2),
        ("query", "Changed research question"),
        ("days", 31),
        ("mode", "local_context"),
    ],
)
def test_manifest_digest_binds_execution_scope(field, value):
    manifest = example("ResearchRunMaterialManifest")
    digest = contracts.compute_manifest_digest(manifest)
    manifest[field] = value
    assert contracts.compute_manifest_digest(manifest) != digest


@pytest.mark.parametrize(
    "field,value",
    [
        ("sourceKey", "source-2"),
        ("pinnedRevision", "v3"),
        ("contentDigest", "c" * 64),
        ("selected", False),
        ("expectedUse", "private_context"),
        ("locator", {"page": 4, "section": None, "locationId": None, "parseVersion": None}),
    ],
)
def test_manifest_digest_binds_every_selected_fixed_material(field, value):
    manifest = example("ResearchRunMaterialManifest")
    digest = contracts.compute_manifest_digest(manifest)
    manifest["materials"][0][field] = value
    assert contracts.compute_manifest_digest(manifest) != digest


def test_unselected_material_is_not_part_of_execution_digest():
    manifest = example("ResearchRunMaterialManifest")
    manifest["materials"][0]["selected"] = False
    digest = contracts.compute_manifest_digest(manifest)
    manifest["materials"][0]["pinnedRevision"] = "not-selected-version"
    assert contracts.compute_manifest_digest(manifest) == digest


def test_initial_digest_needs_neither_digest_itself_nor_post_run_receipts():
    manifest = example("ResearchRunMaterialManifest")
    del manifest["digest"]
    del manifest["receipts"]
    assert contracts.compute_manifest_digest(manifest) == FIXTURE["manifestDigest"]
    # Excluded output fields are validated on the wire, separately from hashing
    # the confirmation inputs. They cannot change or prevent the initial hash.
    manifest["digest"] = "not-an-input"
    manifest["receipts"] = "not-an-input"
    assert contracts.compute_manifest_digest(manifest) == FIXTURE["manifestDigest"]


def ready_examples():
    return (
        contracts.FalsifiableJudgmentCard.model_validate(example("FalsifiableJudgmentCard")),
        contracts.ProjectEvidenceItem.model_validate(example("ProjectEvidenceItem")),
    )


def test_ready_judgment_requires_all_six_original_route_fields_without_invention():
    card, evidence = ready_examples()
    assert contracts.validate_ready_judgment(card, [evidence]) == []
    for field in contracts.RouteFields.model_fields:
        draft = card.model_copy(deep=True)
        setattr(draft.route, field, " \n ")
        before = draft.model_dump()
        errors = contracts.validate_ready_judgment(draft, [evidence])
        assert [error.field for error in errors] == [f"route.{field}"]
        assert all(error.code == "required" for error in errors)
        assert draft.model_dump() == before
    assert len(contracts.RouteFields.model_fields) == 6


def test_empty_draft_is_valid_but_all_ready_omissions_are_reported():
    card, _ = ready_examples()
    card.route = contracts.RouteFields()
    card.experiment = None
    card.supportingEvidenceIds = []
    errors = contracts.validate_ready_judgment(card)
    assert {error.field for error in errors} == {
        *(f"route.{field}" for field in contracts.RouteFields.model_fields),
        "experiment.baseline",
        "experiment.intervention",
        "experiment.metric",
        "experiment.decisionRule",
        "supportingEvidenceIds",
    }


@pytest.mark.parametrize("field", ["baseline", "intervention", "metric", "decisionRule"])
def test_ready_judgment_requires_explicit_experiment_rules(field):
    card, evidence = ready_examples()
    setattr(card.experiment, field, " ")
    assert [error.field for error in contracts.validate_ready_judgment(card, [evidence])] == [
        f"experiment.{field}"
    ]


@pytest.mark.parametrize(
    "failure", ["absent", "cross_project", "no_locator", "unversioned_location", "not_supporting"]
)
def test_ready_judgment_requires_resolved_support_in_the_same_project(failure):
    card, evidence = ready_examples()
    if failure == "cross_project":
        evidence.projectId = "other-project"
    if failure in {"no_locator", "unversioned_location"}:
        evidence.locator = contracts.EvidenceLocator(
            page=None,
            section=None,
            locationId="l" if failure == "unversioned_location" else None,
            parseVersion=None,
        )
    if failure == "not_supporting":
        card.supportingEvidenceIds = []
    errors = contracts.validate_ready_judgment(card, [] if failure == "absent" else [evidence])
    assert [error.code for error in errors] == ["support_locator_required"]


def test_matrix_does_not_turn_unknown_into_refutation():
    entry = contracts.MechanismMatrixEntry.model_validate(example("MechanismMatrixEntry"))
    assert entry.comparable is False
    assert entry.relation == "unknown"
    for field in contracts.CONDITION_FIELDS:
        changed = example("MechanismMatrixEntry")
        changed["conditions"] = example("Conditions")
        changed["comparable"] = True
        changed["conditions"][field] = None
        with pytest.raises(ValidationError, match="comparable=false"):
            contracts.MechanismMatrixEntry.model_validate(changed)


def test_json_schema_and_typescript_generation_are_deterministic_and_current():
    spec = importlib.util.spec_from_file_location(
        "export_contracts", ROOT / "server/scripts/export_research_contracts.py"
    )
    generator = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(generator)
    assert generator.generated_files() == generator.generated_files()
    for path, content in generator.generated_files().items():
        assert path.read_bytes() == content.encode("utf-8"), f"Run exporter for {path.name}"
    schema = contracts.export_research_json_schema()
    assert set(schema["$defs"]) == set(MODELS)
    assert all(
        definition["additionalProperties"] is False for definition in schema["$defs"].values()
    )
