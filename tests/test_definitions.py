"""Static checks of the submitted configuration files (ASL, EventBridge, Scheduler)."""

import json
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
ASL = {
    "order": ROOT / "statemachines" / "order-processing.asl.json",
    "report": ROOT / "statemachines" / "order-reporting.asl.json",
}
ERROR_CLASSES = {
    "TransientError",
    "PaymentGatewayTemporaryError",
    "PaymentDeclinedError",
}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def walk(states):
    """Yield (name, state) for all states, including Parallel branches and Map processors."""
    for name, state in states.items():
        yield name, state
        for branch in state.get("Branches", []):
            yield from walk(branch["States"])
        if "ItemProcessor" in state:
            yield from walk(state["ItemProcessor"]["States"])


def transitions(state):
    targets = [state.get("Next"), state.get("Default")]
    targets += [c.get("Next") for c in state.get("Choices", [])]
    targets += [c.get("Next") for c in state.get("Catch", [])]
    return [t for t in targets if t]


@pytest.mark.parametrize("which", ["order", "report"])
def test_every_transition_target_exists_and_every_state_is_reachable(which):
    definition = load(ASL[which])

    def check_scope(scope):
        names = set(scope["States"])
        assert scope["StartAt"] in names
        reachable, todo = set(), [scope["StartAt"]]
        while todo:
            name = todo.pop()
            if name in reachable:
                continue
            reachable.add(name)
            state = scope["States"][name]
            for target in transitions(state):
                assert target in names, f"{name} -> {target} does not exist"
                todo.append(target)
            for branch in state.get("Branches", []):
                check_scope(branch)
            if "ItemProcessor" in state:
                check_scope(state["ItemProcessor"])
            terminal = state["Type"] in ("Succeed", "Fail") or state.get("End") is True
            assert terminal or transitions(state), f"{name} has no way out"
        assert reachable == names, f"unreachable states: {names - reachable}"

    check_scope(definition)


def test_order_workflow_has_all_required_constructs():
    states = dict(walk(load(ASL["order"])["States"]))
    types = [s["Type"] for s in states.values()]
    assert types.count("Choice") >= 1 and "Parallel" in types and "Map" in types
    assert "Succeed" in types and "Fail" in types
    lambda_tasks = [n for n, s in states.items() if s.get("Resource") == "arn:aws:states:::lambda:invoke"]
    assert len(lambda_tasks) >= 5
    assert all("Retry" in states[n] for n in lambda_tasks), "every Lambda task must retry transient errors"
    assert any("Catch" in s for s in states.values())
    payment = states["ProcessPayment"]
    assert payment["Retry"][0]["ErrorEquals"] == ["PaymentGatewayTemporaryError"]
    caught = [c["ErrorEquals"][0] for c in payment["Catch"]]
    assert caught[:2] == ["PaymentDeclinedError", "PaymentGatewayTemporaryError"] and caught[-1] == "States.ALL"


def test_report_waits_for_late_writes_and_is_stored_as_a_json_object():
    states = load(ASL["report"])["States"]
    lambda_timeout = int(re.search(r"timeout\s+= .*: (\d+)", (ROOT / "infra" / "lambda.tf").read_text(encoding="utf-8")).group(1))
    assert states["WaitForLateWrites"]["Seconds"] > lambda_timeout
    # A string Body would be JSON-encoded a second time by the S3 integration.
    assert states["StoreReportInS3"]["Arguments"]["Body"] == "{% $report %}"


def test_error_names_in_asl_match_python_exception_classes():
    from orderlib import errors

    for path in ASL.values():
        text = path.read_text(encoding="utf-8")
        for name in re.findall(r'"([A-Z][A-Za-z]+Error)"', text):
            assert hasattr(errors, name), f"{path.name} references {name}, which no Lambda raises"
    assert ERROR_CLASSES <= set(dir(errors))


def test_templates_only_use_known_terraform_variables():
    expected = {
        "order": {
            "validate_order_arn",
            "register_order_arn",
            "check_customer_arn",
            "check_product_arn",
            "calculate_total_arn",
            "reserve_inventory_arn",
            "process_payment_arn",
            "finalize_order_arn",
            "send_notification_arn",
            "orders_table",
        },
        "report": {"aggregate_orders_arn", "bucket_name"},
    }
    for which, path in ASL.items():
        text = path.read_text(encoding="utf-8")
        assert "%{" not in text, "templatefile would treat %{ as a directive"
        assert set(re.findall(r"\$\{([a-z_]+)\}", text)) == expected[which]
    # Terraform passes one ARN per function: <name with _>_arn
    assert '"${replace(k, "-", "_")}_arn" => f.arn' in (ROOT / "infra" / "stepfunctions.tf").read_text(encoding="utf-8")
    lambda_tf = (ROOT / "infra" / "lambda.tf").read_text(encoding="utf-8")
    for var in expected["order"] - {"orders_table"}:
        assert var.removesuffix("_arn").replace("_", "-") + " = {" in lambda_tf


def _matches(pattern, event):
    """Tiny evaluator for the operators used in our rule (exact values and wildcard)."""
    for key, rule in pattern.items():
        value = event.get(key)
        if isinstance(rule, dict):
            if not isinstance(value, dict) or not _matches(rule, value):
                return False
            continue
        ok = False
        for option in rule:
            if isinstance(option, dict) and "wildcard" in option:
                regex = "^" + ".*".join(map(re.escape, option["wildcard"].split("*"))) + "$"
                ok |= isinstance(value, str) and re.match(regex, value) is not None
            else:
                ok |= value == option
        if not ok:
            return False
    return True


@pytest.mark.parametrize(
    "key, detail_type, should_start",
    [
        ("incoming/ORD-1001.json", "Object Created", True),
        ("incoming/batch/ORD-1002.json", "Object Created", True),
        ("incoming/readme.txt", "Object Created", False),
        ("incoming/", "Object Created", False),  # console "create folder" placeholder
        ("notifications/ORD-1001/CONFIRMED.json", "Object Created", False),  # our own outbox
        ("reports/2026/12/17/order-summary.json", "Object Created", False),  # our own reports
        ("incoming/ORD-1001.json", "Object Deleted", False),
    ],
)
def test_event_rule_filters_relevant_events_only(key, detail_type, should_start):
    text = (ROOT / "eventbridge" / "order-file-uploaded.pattern.json").read_text(encoding="utf-8")
    pattern = json.loads(text.replace("${bucket_name}", "my-bucket").replace("${incoming_prefix}", "incoming/"))
    event = {"source": "aws.s3", "detail-type": detail_type, "detail": {"bucket": {"name": "my-bucket"}, "object": {"key": key}}}
    assert _matches(pattern, event) is should_start
    other_bucket = {**event, "detail": {"bucket": {"name": "other"}, "object": {"key": key}}}
    assert _matches(pattern, other_bucket) is False


def test_schedule_template_renders_to_valid_json():
    text = (ROOT / "eventbridge" / "report-schedule.json").read_text(encoding="utf-8")
    rendered = re.sub(r"\$\{period_minutes\}", "5", text)
    rendered = re.sub(r"\$\{[a-z_]+\}", "x", rendered)
    config = json.loads(rendered)
    assert config["FlexibleTimeWindow"]["Mode"] == "OFF"
    assert config["Target"]["Input"]["scheduledTime"] == "<aws.scheduler.scheduled-time>"
    assert config["Target"]["Input"]["periodMinutes"] == 5
