"""Tests for intents.reconciler — additive YAML → Sber sync."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import AsyncMock

import pytest
from salute_client.home.dto.union import UnionDto
from salute_scenarios.spec import (
    IntentAction,
    IntentSpec,
    IntentTrigger,
)

from custom_components.sberhome.intents.marker import build_description
from custom_components.sberhome.intents.reconciler import (
    _resolve_home_id,
    reconcile_intents,
)

TWO_HOMES = [
    UnionDto(id="home-1", name="Дом", group_type="HOME"),
    UnionDto(id="home-2", name="Дача", group_type="HOME"),
]


def _yaml_spec(name: str, slug: str, phrases=None, actions=None) -> IntentSpec:
    """YAML-loader-style IntentSpec с yaml_slug в raw_extras."""
    return IntentSpec(
        id=None,
        name=name,
        phrases=phrases or [f"фраза {slug}"],
        actions=actions or [IntentAction(type="ha_event_only", data={})],
        enabled=True,
        description="",
        raw_extras={"yaml_slug": slug},
    )


def _sber_spec(
    id_: str,
    name: str,
    slug: str | None = None,
    phrases=None,
    actions=None,
    triggers=None,
) -> IntentSpec:
    """Sber-side IntentSpec — с HA-managed marker'ом в description если slug задан."""
    return IntentSpec(
        id=id_,
        name=name,
        phrases=phrases or [f"фраза {id_}"],
        triggers=triggers or [],
        actions=actions or [IntentAction(type="ha_event_only", data={})],
        enabled=True,
        description=build_description(slug) if slug else "",
    )


def _make_service(existing: list[IntentSpec]):
    """Mock IntentService — list/create/update."""
    svc = AsyncMock()
    svc.list_intents = AsyncMock(return_value=existing)
    svc.create_intent = AsyncMock(
        side_effect=lambda s: IntentSpec(
            id=f"created-{s.raw_extras.get('yaml_slug')}",
            name=s.name,
            phrases=s.phrases,
            actions=s.actions,
            enabled=s.enabled,
            description=s.description,
            raw_extras=s.raw_extras,
        )
    )
    svc.update_intent = AsyncMock()
    svc.delete_intent = AsyncMock()
    return svc


class TestScenarioLinks:
    async def test_rejected_rebind_does_not_change_the_next_update(self):
        service = _make_service([_sber_spec("one", "Morning"), _sber_spec("two", "Other")])
        bindings = {"morning": "one"}
        spec = _yaml_spec("Morning", "morning")
        service.update_intent.side_effect = RuntimeError("rejected")
        failed = await reconcile_intents(service, [replace(spec, id="two")], bindings=bindings)
        assert failed.failed and bindings == {"morning": "one"}
        service.update_intent.side_effect = None
        service.update_intent.reset_mock()
        await reconcile_intents(service, [spec], bindings=bindings)
        assert [a.args[0] for a in service.update_intent.await_args_list] == ["one"]

    async def test_learn_marker_then_rename_without_description(self):
        spec = _yaml_spec("Morning", "morning")
        old = _sber_spec("one", "Morning", "morning", phrases=spec.phrases)
        bindings = {}
        service = _make_service([old])
        report = await reconcile_intents(service, [spec], bindings=bindings)
        assert report.unchanged == ["morning"]
        assert bindings == {"morning": "one"}
        service.list_intents.return_value = [replace(old, description="")]
        report = await reconcile_intents(service, [replace(spec, name="New")], bindings=bindings)
        assert report.updated == ["morning"]
        assert service.update_intent.await_args.args[0] == "one"
        service.create_intent.assert_not_awaited()
        report = await reconcile_intents(service, [], bindings=bindings)
        assert report.orphans == ["morning"]
        service.delete_intent.assert_not_awaited()

    @pytest.mark.parametrize("marker", [None, "morning"])
    async def test_existing_duplicates_require_explicit_selection(self, marker):
        service = _make_service([_sber_spec(sid, "Morning", marker) for sid in ("one", "two")])
        spec = _yaml_spec("Morning", "morning")
        bindings = {}
        result = await reconcile_intents(service, [spec], bindings=bindings)
        assert result.failed and "scenario_id" in result.failed[0][1]
        service.update_intent.assert_not_awaited()
        result = await reconcile_intents(service, [replace(spec, id="two")], bindings=bindings)
        assert result.updated == ["morning"] and bindings == {"morning": "two"}
        assert service.update_intent.await_args.args[0] == "two"
        service.delete_intent.assert_not_awaited()
        service.create_intent.assert_not_awaited()

    async def test_blank_name_does_not_prove_absence(self):
        service = _make_service([_sber_spec("one", " ")])
        report = await reconcile_intents(service, [_yaml_spec("Morning", "morning")])
        assert report.failed
        service.create_intent.assert_not_awaited()

    async def test_same_name_in_another_home_does_not_prevent_creation(self):
        service = _make_service([replace(_sber_spec("other", "Morning"), home_id="home-2")])
        result = await reconcile_intents(
            service, [_yaml_spec("Morning", "morning")], homes=TWO_HOMES
        )
        assert result.created == ["morning"]
        service.update_intent.assert_not_awaited()

    @pytest.mark.parametrize("marker", ["other", None])
    async def test_cannot_reassign_another_slug(self, marker):
        service = _make_service([_sber_spec("one", "Other", marker)])
        bindings = {} if marker else {"other": "one"}
        spec = replace(_yaml_spec("Morning", "morning"), id="one")
        result = await reconcile_intents(service, [spec], bindings=bindings)
        assert result.failed and "another" in result.failed[0][1]
        service.update_intent.assert_not_awaited()
        service.create_intent.assert_not_awaited()

    @pytest.mark.parametrize("found", [True, False])
    async def test_incomplete_list_resolves_by_id_or_fails_closed(self, found):
        service = _make_service([])
        spec = _yaml_spec("Morning", "morning")
        service.get_intent.return_value = (
            _sber_spec("one", "Morning", phrases=spec.phrases) if found else None
        )
        result = await reconcile_intents(service, [spec], bindings={"morning": "one"})
        service.get_intent.assert_awaited_once_with("one")
        assert bool(result.failed) is not found
        assert result.unchanged == (["morning"] if found else [])
        service.create_intent.assert_not_awaited()

    async def test_no_id_is_not_a_success(self):
        service = _make_service([])
        spec = _yaml_spec("Morning", "morning")
        service.create_intent = AsyncMock(return_value=spec)
        bindings = {}
        report = await reconcile_intents(service, [spec], bindings=bindings)
        assert report.failed and report.created == [] and bindings == {}


class TestReconcileCreatePath:
    @pytest.mark.asyncio
    async def test_creates_new_intents(self):
        """YAML с 2 intent'ами, Sber пустой → оба создаются."""
        svc = _make_service(existing=[])
        yamls = [_yaml_spec("Morning", "morning"), _yaml_spec("Evening", "evening")]
        report = await reconcile_intents(svc, yamls)
        assert sorted(report.created) == ["evening", "morning"]
        assert report.updated == []
        assert report.unchanged == []
        assert svc.create_intent.await_count == 2
        # Marker подставлен в description перед отправкой
        sent_descs = [c.args[0].description for c in svc.create_intent.await_args_list]
        assert all("slug=" in d for d in sent_descs)


class TestReconcileUpdatePath:
    @pytest.mark.asyncio
    async def test_updates_when_yaml_changed(self):
        """YAML отличается от Sber-версии → update."""
        existing = [
            _sber_spec("sber-1", "Morning OLD", "morning", phrases=["старая фраза"]),
        ]
        svc = _make_service(existing=existing)
        yamls = [_yaml_spec("Morning NEW", "morning", phrases=["новая фраза"])]
        report = await reconcile_intents(svc, yamls)
        assert report.updated == ["morning"]
        assert report.created == []
        svc.update_intent.assert_awaited_once()
        # ID существующего intent'а передаётся в update
        args = svc.update_intent.await_args
        assert args.args[0] == "sber-1"
        # Имя из YAML
        assert args.args[1].name == "Morning NEW"

    @pytest.mark.asyncio
    async def test_update_preserves_cloud_triggers(self):
        """YAML их не описывает → device/time-триггеры облака НЕ стираются."""
        cloud_triggers = [
            IntentTrigger(type="time", data={"rrule": "RRULE:FREQ=DAILY"}),
            IntentTrigger(
                type="device",
                data={"device_id": "dev1", "attribute": {"key": "k"}},
            ),
        ]
        existing = [
            _sber_spec(
                "sber-1",
                "Morning OLD",
                "morning",
                phrases=["старая"],
                triggers=cloud_triggers,
            ),
        ]
        svc = _make_service(existing=existing)
        yamls = [_yaml_spec("Morning NEW", "morning", phrases=["новая"])]
        report = await reconcile_intents(svc, yamls)
        assert report.updated == ["morning"]
        sent = svc.update_intent.await_args.args[1]
        assert sent.triggers == cloud_triggers

    @pytest.mark.asyncio
    async def test_action_order_difference_is_not_update(self):
        """decode переупорядочивает actions по реестру — reorder ≠ update."""
        acts_a = [
            IntentAction(type="tts", data={"phrase": "hi", "device_ids": ["s"]}),
            IntentAction(type="trigger_notify", data={}),
        ]
        acts_b = [
            IntentAction(type="trigger_notify", data={}),
            IntentAction(type="tts", data={"phrase": "hi", "device_ids": ["s"]}),
        ]
        existing = [
            _sber_spec("sber-1", "N", "morning", phrases=["p"], actions=acts_a),
        ]
        svc = _make_service(existing=existing)
        yamls = [_yaml_spec("N", "morning", phrases=["p"], actions=acts_b)]
        report = await reconcile_intents(svc, yamls)
        assert report.unchanged == ["morning"]
        svc.update_intent.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_unchanged_skips_update(self):
        """YAML равен Sber → unchanged, никаких HTTP."""
        existing = [
            _sber_spec("sber-1", "Morning", "morning", phrases=["доброе утро"]),
        ]
        svc = _make_service(existing=existing)
        yamls = [_yaml_spec("Morning", "morning", phrases=["доброе утро"])]
        report = await reconcile_intents(svc, yamls)
        assert report.unchanged == ["morning"]
        assert report.updated == []
        assert report.created == []
        svc.update_intent.assert_not_awaited()

    @pytest.mark.parametrize(
        "yaml_changes",
        [
            {"phrases": ["другая фраза"]},
            {"enabled": False},
            {
                "actions": [
                    IntentAction(type="ha_event_only", data={}),
                    IntentAction(type="tts", data={"phrase": "hi", "device_ids": ["s"]}),
                ]
            },
        ],
        ids=["phrases", "enabled", "action-count"],
    )
    @pytest.mark.asyncio
    async def test_any_wire_relevant_difference_updates(self, yaml_changes):
        """Имя совпадает, но фразы, включённость или число действий — нет."""
        existing = [_sber_spec("sber-1", "Morning", "morning", phrases=["доброе утро"])]
        svc = _make_service(existing=existing)
        yaml = _yaml_spec("Morning", "morning", phrases=["доброе утро"])

        report = await reconcile_intents(svc, [replace(yaml, **yaml_changes)])

        assert report.updated == ["morning"]
        svc.update_intent.assert_awaited_once()

    @pytest.mark.parametrize("hint", [("yaml_home_name", "Дача"), ("yaml_home_id", "home-2")])
    @pytest.mark.asyncio
    async def test_home_set_in_yaml_moves_existing_intent(self, hint):
        """Дом, заданный в YAML, отличается от облачного → update в новый дом.

        Раньше сравнение шло по YAML-спеке без home_id, и перенос сценария в
        другой дом через YAML навсегда оставался «unchanged».
        """
        existing = [
            replace(
                _sber_spec("sber-1", "Morning", "morning", phrases=["доброе утро"]),
                home_id="home-1",
            )
        ]
        svc = _make_service(existing=existing)
        yaml = _yaml_spec("Morning", "morning", phrases=["доброе утро"])
        yaml.raw_extras[hint[0]] = hint[1]

        report = await reconcile_intents(svc, [yaml], homes=TWO_HOMES)

        assert report.updated == ["morning"]
        assert svc.update_intent.await_args.args[1].home_id == "home-2"

    @pytest.mark.asyncio
    async def test_intent_without_home_in_yaml_stays_where_user_moved_it(self):
        """Без явного дома в YAML облачный дом не перезаписывается домом по умолчанию."""
        existing = [
            replace(
                _sber_spec("sber-1", "Morning", "morning", phrases=["доброе утро"]),
                home_id="home-2",
            )
        ]
        svc = _make_service(existing=existing)
        yaml = _yaml_spec("Morning", "morning", phrases=["доброе утро"])

        report = await reconcile_intents(svc, [yaml], homes=TWO_HOMES)

        assert report.unchanged == ["morning"]
        svc.update_intent.assert_not_awaited()


class TestReconcileOrphans:
    @pytest.mark.asyncio
    async def test_orphans_not_deleted(self):
        """HA-managed intent в Sber без YAML-counterpart → orphan (NOT deleted)."""
        existing = [
            _sber_spec("sber-orphan", "Old", "old_intent"),
        ]
        svc = _make_service(existing=existing)
        yamls: list[IntentSpec] = []  # пустой YAML
        report = await reconcile_intents(svc, yamls)
        assert report.orphans == ["old_intent"]
        assert report.created == []
        assert report.updated == []
        # Подтверждаем, что delete НЕ вызывался — additive mode.
        svc.delete_intent.assert_not_awaited()

    @pytest.mark.asyncio
    async def test_user_created_ignored(self):
        """Sber-intent без marker — не считается ни orphan'ом, ни managed."""
        user_intent = _sber_spec("sber-user", "User Intent", slug=None)
        svc = _make_service(existing=[user_intent])
        yamls = [_yaml_spec("New", "new_one")]
        report = await reconcile_intents(svc, yamls)
        assert report.orphans == []  # не в managed-by-slug, не orphan
        assert report.created == ["new_one"]


class TestReconcileFailureIsolation:
    @pytest.mark.asyncio
    async def test_failed_one_does_not_block_others(self):
        """Ошибка create в одном intent'е не блокирует обработку других."""
        svc = _make_service(existing=[])
        svc.create_intent.side_effect = [
            RuntimeError("boom"),  # первый — упал
            IntentSpec(id="ok-1", name="B", phrases=["b"], actions=[]),
        ]
        yamls = [_yaml_spec("A", "a"), _yaml_spec("B", "b")]
        report = await reconcile_intents(svc, yamls)
        assert ("a", "boom") in report.failed
        assert "b" in report.created

    @pytest.mark.asyncio
    async def test_list_failure_marks_all_as_failed(self):
        """list_intents упал → все YAML-specs идут в failed."""
        svc = _make_service(existing=[])
        svc.list_intents.side_effect = RuntimeError("list_failed")
        yamls = [_yaml_spec("A", "a"), _yaml_spec("B", "b")]
        report = await reconcile_intents(svc, yamls)
        assert len(report.failed) == 2
        assert all("list_intents failed" in reason for _, reason in report.failed)


# ---------------------------------------------------------------------------
# Home selector tests (YAML `home` / `home_id`)
# ---------------------------------------------------------------------------


HOMES = [
    UnionDto(id="home-main", name="Мой дом"),
    UnionDto(id="home-dacha", name="Дача"),
]


class TestResolveHomeId:
    def test_explicit_id_used_directly(self):
        spec = _yaml_spec("X", "x")
        spec.raw_extras["yaml_home_id"] = "home-explicit"
        home_id, warning = _resolve_home_id(spec, HOMES)
        assert home_id == "home-explicit"
        assert warning is None

    def test_name_resolves_by_exact_match(self):
        spec = _yaml_spec("X", "x")
        spec.raw_extras["yaml_home_name"] = "Дача"
        home_id, warning = _resolve_home_id(spec, HOMES)
        assert home_id == "home-dacha"
        assert warning is None

    def test_name_resolves_case_and_whitespace_tolerant(self):
        spec = _yaml_spec("X", "x")
        spec.raw_extras["yaml_home_name"] = "  ДАЧА  "
        home_id, warning = _resolve_home_id(spec, HOMES)
        assert home_id == "home-dacha"
        assert warning is None

    def test_name_not_found_returns_warning(self):
        spec = _yaml_spec("X", "x")
        spec.raw_extras["yaml_home_name"] = "Несуществующий дом"
        home_id, warning = _resolve_home_id(spec, HOMES)
        assert home_id is None
        assert warning is not None
        assert "Несуществующий дом" in warning

    def test_default_is_first_home(self):
        """Без явного home/home_id — берётся первый дом списка."""
        spec = _yaml_spec("X", "x")
        home_id, warning = _resolve_home_id(spec, HOMES)
        assert home_id == "home-main"
        assert warning is None

    def test_empty_homes_returns_none(self):
        """Если домов нет — пустой результат без warning'а
        (Sber подставит default сам)."""
        spec = _yaml_spec("X", "x")
        home_id, warning = _resolve_home_id(spec, [])
        assert home_id is None
        assert warning is None

    def test_explicit_id_priority_over_name(self):
        """Если оба заданы — id побеждает."""
        spec = _yaml_spec("X", "x")
        spec.raw_extras["yaml_home_id"] = "home-via-id"
        spec.raw_extras["yaml_home_name"] = "Мой дом"
        home_id, _ = _resolve_home_id(spec, HOMES)
        assert home_id == "home-via-id"


class TestReconcileWithHomes:
    @pytest.mark.asyncio
    async def test_default_home_applied_to_new_intent(self):
        svc = _make_service(existing=[])
        yamls = [_yaml_spec("X", "x")]
        await reconcile_intents(svc, yamls, homes=HOMES)
        # В create_intent должен попасть spec с home_id default-дома.
        sent_spec = svc.create_intent.await_args[0][0]
        assert sent_spec.home_id == "home-main"

    @pytest.mark.asyncio
    async def test_explicit_home_name_applied(self):
        svc = _make_service(existing=[])
        spec = _yaml_spec("X", "x")
        spec.raw_extras["yaml_home_name"] = "Дача"
        await reconcile_intents(svc, [spec], homes=HOMES)
        sent_spec = svc.create_intent.await_args[0][0]
        assert sent_spec.home_id == "home-dacha"

    @pytest.mark.asyncio
    async def test_unknown_home_marks_failed_skips_create(self):
        svc = _make_service(existing=[])
        spec = _yaml_spec("X", "x")
        spec.raw_extras["yaml_home_name"] = "Не существует"
        report = await reconcile_intents(svc, [spec], homes=HOMES)
        assert len(report.failed) == 1
        assert report.failed[0][0] == "x"
        assert "Не существует" in report.failed[0][1]
        svc.create_intent.assert_not_awaited()
