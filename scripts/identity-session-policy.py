"""Run under Authentik 2026.8.6 ak shell with mode check, apply, verify or rollback."""

from authentik.core.models import User
from authentik.flows.models import FlowStageBinding
from authentik.policies.engine import PolicyEngine
from authentik.policies.expression.models import ExpressionPolicy
from authentik.policies.models import PolicyBinding
from authentik.stages.user_login.models import UserLoginStage
from django.db import transaction

FLOWS = {
    "default-authentication-flow": ("default-authentication-login", 100),
    "default-source-authentication": ("default-source-authentication-login", 0),
    "default-source-enrollment": ("default-source-enrollment-login", 2),
}
NAME = "socrat-session-superuser"
EXPR = "return request.user.is_superuser"


USER_CLASSES = 2


def require(*, condition: bool) -> None:
    """Stop before committing unexpected configuration."""
    if not condition:
        msg = "Unexpected login configuration; stopped"
        raise RuntimeError(msg)


def verify_route(bindings: list[FlowStageBinding]) -> None:
    """Check both login paths with active users."""
    users = User.objects.filter(is_active=True, type__in=["internal", "external"])
    samples: dict[bool, User] = {}
    for user in users:
        samples.setdefault(user.is_superuser, user)
        if len(samples) == USER_CLASSES:
            break
    require(condition=len(samples) == USER_CLASSES)
    for admin, user in samples.items():
        results = []
        for binding in bindings:
            engine = PolicyEngine(binding, user)
            engine.use_cache = False
            engine.request.context["pending_user"] = user
            engine.build()
            results.append(engine.passing)
        print("admin", admin, "short/regular", results)
        require(condition=results == [admin, not admin])


def configure_flow(slug: str, name: str, order: int, policy: ExpressionPolicy, mode: str) -> None:
    """Check or update both login stages in one flow."""
    installed = mode in ("verify", "rollback")
    stage = UserLoginStage.objects.select_for_update().get(name=name)
    require(condition=stage.session_duration == ("hours=12" if installed else "seconds=0"))
    require(condition=stage.remember_me_offset == "seconds=0")
    rows = FlowStageBinding.objects.filter(target__slug=slug)
    short = rows.get(stage=stage, order=order, evaluate_on_plan=False, re_evaluate_policies=True)
    require(condition=rows.filter(order__gte=order).count() == (2 if installed else 1))
    attrs = {
        key: getattr(stage, key)
        for key in (
            "network_binding",
            "geoip_binding",
            "terminate_other_sessions",
            "remember_device",
        )
    }
    attrs.update(
        name="socrat-regular-" + slug,
        session_duration="days=7",
        remember_me_offset="days=23",
    )
    if installed:
        regular = UserLoginStage.objects.get(**attrs)
        require(condition=FlowStageBinding.objects.filter(stage=regular).count() == 1)
        second = rows.get(
            stage=regular,
            order=order + 1,
            evaluate_on_plan=False,
            re_evaluate_policies=True,
        )
        for binding, negate in ((short, False), (second, True)):
            link = PolicyBinding.objects.get(target=binding)
            require(
                condition=link.policy_id == policy.pk and link.enabled and link.negate == negate
            )
        if mode == "verify":
            verify_route([short, second])
        else:
            PolicyBinding.objects.filter(target__in=[short, second]).delete()
            second.delete()
            regular.delete()
            stage.session_duration = "seconds=0"
    else:
        require(condition=not PolicyBinding.objects.filter(target=short).exists())
        regular = UserLoginStage.objects.create(**attrs)
        second = FlowStageBinding.objects.create(
            target=short.target,
            stage=regular,
            order=order + 1,
            evaluate_on_plan=False,
            re_evaluate_policies=True,
            invalid_response_action=short.invalid_response_action,
        )
        for binding, negate in ((short, False), (second, True)):
            PolicyBinding.objects.create(
                target=binding,
                policy=policy,
                negate=negate,
                order=0,
                failure_result=False,
            )
        stage.session_duration = "hours=12"
        if mode in ("check", "apply"):
            verify_route([short, second])
    if mode != "verify":
        stage.save(update_fields=["session_duration"])
    print(slug, mode)


def run(mode: str) -> None:
    """Process all flows atomically, rolling back dry runs."""
    with transaction.atomic():
        require(condition=mode in ("check", "apply", "verify", "rollback"))
        installed = mode in ("verify", "rollback")
        if installed:
            policy = ExpressionPolicy.objects.get(name=NAME, expression=EXPR)
            require(
                condition=PolicyBinding.objects.filter(policy=policy).count()
                == USER_CLASSES * len(FLOWS)
            )
        else:
            policy = ExpressionPolicy.objects.create(name=NAME, expression=EXPR)
        for slug, (name, order) in FLOWS.items():
            configure_flow(slug, name, order, policy, mode)
        if mode == "rollback":
            policy.delete()
        if mode == "check":
            transaction.set_rollback(True)
