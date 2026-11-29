"""Bind mining to retained observations from the existing Pi call owner.

This is SDK-call evidence, not a wire capture, checkpoint attestation or an OS
trust boundary. The registered tool supplies allowlisted callback observations;
model tool arguments cannot supply them. A process with the same user's file and
helper access can still fabricate a fresh record. Content hashes bind records,
not the physical origin of a model response. No record raises source authority.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit, urlunsplit
import uuid

from harness import research_mining as mining

SCHEMA = "research-mining-call-observation/v1"
BINDING_SCHEMA = "research-mining-execution-binding/v1"
CALL_SCHEMA = "research-mining-call-record/v1"
EXECUTION_SCHEMA = "research-mining-execution/v1"
PROVENANCE_SCHEMA = "research-mining-execution-provenance/v1"
SCOPE = "sdk_call_observation"
MAX_OBSERVATION_BYTES = 384 * 1024
HASH = re.compile(r"[a-f0-9]{64}\Z")
PAYLOAD_FIELDS = {"model", "messages", "stream", "max_tokens", "max_completion_tokens",
                  "temperature", "top_p", "top_k", "min_p", "repeat_penalty",
                  "frequency_penalty", "presence_penalty", "seed", "n", "store",
                  "reasoning_effort", "stream_options", "chat_template_kwargs", "tools", "tool_choice"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def wire(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def digest(value):
    return hashlib.sha256(value).hexdigest()


def fields(value, names, message):
    require(isinstance(value, dict) and set(value) == set(names), message)


def identifier(value):
    try:
        return isinstance(value, str) and str(uuid.UUID(value)) == value
    except (ValueError, AttributeError):
        return False


def source_pins():
    observer = Path(__file__).resolve().parents[1] / "adapters/pi/research/mining-call-observer.ts"
    return {"observer_source_sha256": digest(observer.read_bytes()),
            "owner_source_sha256": digest(observer.with_name("research-tools.ts").read_bytes()),
            "validator_source_sha256": digest(Path(__file__).read_bytes())}


def new_binding(session_id):
    require(isinstance(session_id, str) and 1 <= len(session_id) <= 256, "Mining observation needs a native session")
    return {"schema": BINDING_SCHEMA, "plan_instance_id": str(uuid.uuid4()), "session_id": session_id,
            "observation_schema": SCHEMA, **source_pins()}


def validate_binding(plan_record, session_id=None):
    binding = plan_record["payload"].get("execution_binding")
    fields(binding, {"schema", "plan_instance_id", "session_id", "observation_schema",
                     "observer_source_sha256", "owner_source_sha256", "validator_source_sha256"}, "Missing observed mining plan binding")
    require(binding["schema"] == BINDING_SCHEMA and binding["observation_schema"] == SCHEMA
            and identifier(binding["plan_instance_id"]), "Invalid observed mining plan instance")
    require(isinstance(binding["session_id"], str) and 1 <= len(binding["session_id"]) <= 256
            and plan_record.get("session_id") == binding["session_id"], "Mining plan/session binding differs")
    if session_id is not None:
        require(session_id == binding["session_id"], "Mining belongs to another native session")
    require(all(binding.get(key) == value for key, value in source_pins().items()), "Mining observation source changed")
    return binding


def _payload_shape(row):
    fields(row, {"sha256", "payload_json", "omitted_fields"}, "Invalid observed provider payload")
    require(isinstance(row["sha256"], str) and HASH.fullmatch(row["sha256"])
            and isinstance(row["payload_json"], str)
            and type(row["omitted_fields"]) is int and row["omitted_fields"] >= 0,
            "Invalid observed payload digest/redaction")
    def unique(pairs):
        require(len(dict(pairs)) == len(pairs), "Duplicate observed payload key")
        return dict(pairs)
    payload = json.loads(row["payload_json"], object_pairs_hook=unique)
    require(isinstance(payload, dict) and not set(payload) - PAYLOAD_FIELDS, "Unapproved provider payload field")
    for key, value in payload.items():
        if key == "messages":
            require(isinstance(value, list) and len(value) <= 8, "Invalid observed message list")
            for message in value:
                fields(message, {"role", "content"}, "Unapproved observed message field")
                require(isinstance(message["role"], str) and len(message["role"]) <= 32, "Invalid observed message role")
                content = message["content"]
                require(isinstance(content, (str, list)), "Invalid observed message content")
                if isinstance(content, list):
                    require(len(content) <= 8, "Observed message parts exceed limit")
                    for part in content:
                        fields(part, {"type", "text"}, "Unapproved observed message part")
                        require(part["type"] == "text" and isinstance(part["text"], str), "Invalid observed text part")
        elif key in {"stream_options", "chat_template_kwargs"}:
            allowed = {"include_usage"} if key == "stream_options" else {"enable_thinking", "preserve_thinking"}
            require(isinstance(value, dict) and not set(value) - allowed
                    and all(type(item) is bool for item in value.values()), "Unapproved nested provider option")
        elif key == "tools":
            require(value == [], "Mining observation cannot retain tool definitions")
        elif key == "tool_choice":
            require(value == "none", "Mining observation cannot request a tool")
        elif key in {"model", "reasoning_effort"}:
            require(isinstance(value, str) and len(value) <= 1024, "Invalid observed model/reasoning option")
        elif key in {"stream", "store"}:
            require(type(value) is bool, "Invalid observed boolean option")
        else:
            require(type(value) in (int, float), "Invalid observed numeric option")
    wire(payload)  # Reject non-finite numeric values without recanonicalizing its digest.
    return payload


def validate_observation(value, plan):
    fields(value, {"schema", "scope", "call_id", "source", "shard", "duration_ms", "outcome",
                   "payloads", "attempts", "provider_events", "result", "capture_limited"},
           "Malformed SDK call observation")
    require(value["schema"] == SCHEMA and value["scope"] == SCOPE and identifier(value["call_id"]),
            "Invalid SDK observation identity")
    require(type(value["source"]) is int and 0 <= value["source"] < len(plan["sources"])
            and type(value["shard"]) is int and 0 <= value["shard"] < len(plan["shards"]), "Unknown observed mining slot")
    require(type(value["duration_ms"]) is int and value["duration_ms"] >= 0
            and value["outcome"] in {"returned", "model_error", "cancelled", "deadline"}
            and type(value["capture_limited"]) is bool, "Invalid SDK call outcome")
    require(len(wire(value)) <= MAX_OBSERVATION_BYTES, "SDK observation exceeds its byte limit")
    for name, maximum in (("payloads", 32), ("attempts", 64), ("provider_events", 8192)):
        require(isinstance(value[name], list) and len(value[name]) <= maximum, "SDK observation list exceeds limit")
    for payload in value["payloads"]:
        _payload_shape(payload)
    for attempt in value["attempts"]:
        fields(attempt, {"method", "url_sha256", "route", "status", "content_type", "outcome"}, "Invalid transport observation")
        require(isinstance(attempt["method"], str) and len(attempt["method"]) <= 16
                and isinstance(attempt["url_sha256"], str) and HASH.fullmatch(attempt["url_sha256"]), "Invalid transport request identity")
        route = urlsplit(attempt["route"]) if isinstance(attempt["route"], str) else None
        require(route is not None and route.scheme in {"http", "https"} and route.hostname
                and not route.username and not route.password and not route.query and not route.fragment,
                "Observed route must omit credentials, query and fragment")
        require(attempt["outcome"] in {"pending", "response", "transport_error", "aborted"}, "Invalid transport attempt outcome")
        if attempt["outcome"] == "response":
            require(type(attempt["status"]) is int and 100 <= attempt["status"] <= 599
                    and (attempt["content_type"] is None or isinstance(attempt["content_type"], str)
                         and len(attempt["content_type"]) <= 256), "Invalid observed response metadata")
        else:
            require(attempt["status"] is None and attempt["content_type"] is None, "Unsettled transport has response metadata")
    for event in value["provider_events"]:
        fields(event, {"id", "model", "choices"}, "Unapproved provider event field")
        require(all(event[k] is None or isinstance(event[k], str) and len(event[k]) <= 1024 for k in ("id", "model"))
                and isinstance(event["choices"], list) and len(event["choices"]) <= 8, "Invalid provider event metadata")
        for choice in event["choices"]:
            fields(choice, {"index", "content", "finish_reason", "tool_calls"}, "Unapproved provider choice field")
            require(type(choice["index"]) is int and choice["index"] >= 0
                    and (choice["content"] is None or isinstance(choice["content"], str))
                    and (choice["finish_reason"] is None or isinstance(choice["finish_reason"], str) and len(choice["finish_reason"]) <= 64)
                    and type(choice["tool_calls"]) is bool, "Invalid observed provider choice")
    result = value["result"]
    if result is not None:
        fields(result, {"provider", "model", "api", "responseModel", "responseId", "stopReason", "content"},
               "Unapproved terminal SDK result field")
        require(all(isinstance(result[k], str) and len(result[k]) <= 1024 for k in ("provider", "model", "api", "stopReason"))
                and all(result[k] is None or isinstance(result[k], str) and len(result[k]) <= 1024 for k in ("responseModel", "responseId"))
                and isinstance(result["content"], list) and len(result["content"]) <= 128, "Invalid terminal SDK result")
        for part in result["content"]:
            require(isinstance(part, dict) and isinstance(part.get("type"), str) and len(part["type"]) <= 64,
                    "Invalid terminal SDK content")
            fields(part, {"type", "text"} if part["type"] == "text" else {"type"}, "Unapproved SDK content field")
            require(part["type"] != "text" or isinstance(part["text"], str), "Invalid SDK text")


def _message_text(value):
    return value if isinstance(value, str) else "".join(part["text"] for part in value)


def derive_response(observation, plan):
    """Derive a legacy mining row; no submitted status/text is authoritative."""
    validate_observation(observation, plan)
    s, n = observation["source"], observation["shard"]
    model = plan["spec"]["model"]
    status, text, reason = "malformed", "", "incomplete_sdk_observation"
    result = observation["result"]
    outcome = observation["outcome"]
    reported_models = {e["model"] for e in observation["provider_events"] if e["model"]}
    reported_ids = {e["id"] for e in observation["provider_events"] if e["id"]}
    if outcome in {"cancelled", "deadline", "model_error"}:
        status, reason = outcome, "owner_observed_" + outcome
    elif result is None:
        reason = "missing_terminal_sdk_result"
    elif any(result[key] != model[target] for key, target in (("provider", "provider"), ("model", "id"), ("api", "api"))):
        status, reason = "model_changed", "requested_sdk_model_changed"
    elif len(reported_models) > 1 or (result["responseModel"] and reported_models and result["responseModel"] not in reported_models):
        status, reason = "model_changed", "conflicting_provider_reported_models"
    elif result["stopReason"] in {"error", "aborted", "length"}:
        status = {"error": "model_error", "aborted": "cancelled", "length": "length"}[result["stopReason"]]
        reason = "sdk_" + result["stopReason"]
    else:
        try:
            require(not observation["capture_limited"], "capture_limited")
            require(result["stopReason"] == "stop" and all(p["type"] in {"text", "thinking"} for p in result["content"]), "unsupported_sdk_terminal")
            require(len(observation["payloads"]) == 1, "missing_or_ambiguous_effective_payload")
            captured = observation["payloads"][0]
            payload = _payload_shape(captured)
            require(captured["omitted_fields"] == 0 and digest(captured["payload_json"].encode()) == captured["sha256"], "effective_payload_capture_differs")
            require(len(reported_ids) <= 1 and (not reported_ids or result["responseId"] in reported_ids), "conflicting_provider_response_ids")
            require(not reported_models or reported_models == {model["id"]}
                    or result["responseModel"] in reported_models, "missing_provider_alias_in_sdk_result")
            require(payload.get("model") == model["id"] and payload.get("stream") is True
                    and not payload.get("tools") and payload.get("n", 1) == 1, "effective_payload_model_or_mode_differs")
            budgets = [payload[key] for key in ("max_tokens", "max_completion_tokens") if key in payload]
            require(bool(budgets) and all(type(value) is int and value == model["output_tokens"] for value in budgets)
                    and payload.get("temperature") == 0.1, "effective_payload_generation_budget_or_sampling_differs")
            # Adapters legitimately omit these fields. Their absence is not a
            # claim about server-internal reasoning; a present enable flag must
            # agree with the existing extraction caller's reasoning-off request.
            require(payload.get("reasoning_effort", "none") in {"none", "off"}
                    and payload.get("chat_template_kwargs", {}).get("enable_thinking", False) is False,
                    "effective_payload_reasoning_mode_differs")
            messages = payload.get("messages", [])
            require(len(messages) == 2 and messages[0]["role"] in {"system", "developer"} and messages[1]["role"] == "user"
                    and _message_text(messages[0]["content"]) == plan["system_prompts"][n]
                    and _message_text(messages[1]["content"]) == plan["sources"][s]["user_prompt"], "effective_payload_prompt_differs")
            expected_url = model["base_url"].rstrip("/") + "/chat/completions"
            parsed = urlsplit(expected_url)
            expected_route = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, "", ""))
            attempts = observation["attempts"]
            require(bool(attempts) and all(a["method"] == "POST" and a["route"] == expected_route
                    and a["url_sha256"] == digest(expected_url.encode()) for a in attempts), "transport_route_differs_or_missing")
            require(all(a["outcome"] != "pending" for a in attempts)
                    and attempts[-1]["outcome"] == "response" and 200 <= attempts[-1]["status"] < 300
                    and (attempts[-1]["content_type"] or "").split(";", 1)[0].strip().lower() == "text/event-stream",
                    "missing_successful_transport_response")
            choices = [choice for event in observation["provider_events"] for choice in event["choices"]]
            require(bool(choices) and all(c["index"] == 0 and not c["tool_calls"] for c in choices), "unsupported_provider_choices")
            terminals = [i for i, choice in enumerate(choices) if choice["finish_reason"] is not None]
            require(len(terminals) == 1 and choices[terminals[0]]["finish_reason"] in {"stop", "end"}
                    and not any(c["content"] for c in choices[terminals[0] + 1:]), "missing_or_ambiguous_provider_terminal")
            text = "".join(p["text"] for p in result["content"] if p["type"] == "text")
            require(len(text.encode()) <= 32768 and text == "".join(c["content"] or "" for c in choices), "provider_and_sdk_text_differ")
            status, reason = "ok", "supported_sdk_call_complete"
        except (ValueError, KeyError, TypeError, IndexError) as error:
            text, reason = "", str(error)[:100]
    reported = sorted({e["model"] for e in observation["provider_events"] if e["model"]}
                      | ({result["responseModel"]} if result and result["responseModel"] else set()))
    derived = {"status": status, "reason": reason, "scope": SCOPE, "capture_complete": status == "ok",
               "transport_attempts": len(observation["attempts"]), "requested_model_id": model["id"],
               "provider_reported_models": reported,
               "model_identity_authority": "requested_route_and_provider_report_only"}
    return {"source": s, "shard": n, "status": status, "text": text}, derived


def call_payload(plan_record, plan_id, observation):
    binding = validate_binding(plan_record)
    plan = plan_record["payload"]
    _, derived = derive_response(observation, plan)
    source = plan["sources"][observation["source"]]
    return {"schema": CALL_SCHEMA, "scope": SCOPE, "plan_artifact_id": plan_id,
            "execution_binding": binding, "run_identity_sha256": plan["run_identity_sha256"],
            "input_binding": {"source_artifact_id": source["artifact_id"], "input_text_sha256": source["input_text_sha256"],
                              "user_prompt_sha256": source["user_prompt_sha256"],
                              "system_prompt_sha256": digest(plan["system_prompts"][observation["shard"]].encode())},
            "model": plan["spec"]["model"], "observation": observation, "derived": derived}


def call_records(store, plan_record, plan_id, call_ids):
    plan = plan_record["payload"]
    binding = validate_binding(plan_record)
    require(isinstance(call_ids, list) and len(call_ids) <= len(plan["sources"]) * len(plan["shards"])
            and all(isinstance(key, str) for key in call_ids) and len(set(call_ids)) == len(call_ids), "Invalid or repeated mining call references")
    responses, summaries, slots, ids = [], [], set(), set()
    for key in call_ids:
        record = store.get(key)
        require(record.get("action") == "mine_call" and record.get("identity_sha256") == plan_record["identity_sha256"]
                and record.get("session_id") == binding["session_id"], "Mining call project/session differs")
        payload = record["payload"]
        require(payload.get("plan_artifact_id") == plan_id and payload.get("execution_binding") == binding,
                "Mining call belongs to another plan instance")
        observation = payload.get("observation")
        require(payload == call_payload(plan_record, plan_id, observation), "Stored mining call differs from rederivation")
        row, derived = derive_response(observation, plan)
        slot = row["source"], row["shard"]
        require(slot not in slots and observation["call_id"] not in ids, "Repeated mining slot or call identity")
        slots.add(slot)
        ids.add(observation["call_id"])
        responses.append(row)
        summaries.append({"call_artifact_id": key, "call_id": observation["call_id"],
                          "source": slot[0], "shard": slot[1], **derived})
    return responses, summaries


def execution_payload(plan_record, plan_id, call_ids, cancelled, timed_out):
    require(type(cancelled) is bool and type(timed_out) is bool, "Invalid mining cancellation state")
    return {"schema": EXECUTION_SCHEMA, "scope": SCOPE, "plan_artifact_id": plan_id,
            "execution_binding": validate_binding(plan_record), "run_identity_sha256": plan_record["payload"]["run_identity_sha256"],
            "call_artifact_ids": call_ids, "cancelled": cancelled, "timed_out": timed_out}


def rederive_result(store, plan_record, plan_id, execution_id):
    """Recompute every mining field from an immutable settlement and its calls."""
    plan = plan_record["payload"]
    binding = validate_binding(plan_record)
    record = store.get(execution_id)
    require(record.get("action") == "mine_execution" and record.get("identity_sha256") == plan_record["identity_sha256"]
            and record.get("session_id") == binding["session_id"], "Mining execution project/session differs")
    execution = record["payload"]
    require(execution == execution_payload(plan_record, plan_id, execution.get("call_artifact_ids"),
                                          execution.get("cancelled"), execution.get("timed_out")),
            "Mining execution belongs to another plan or differs from its contract")
    responses, summaries = call_records(store, plan_record, plan_id, execution["call_artifact_ids"])
    payload = mining.finish(plan, responses, cancelled=execution["cancelled"], timed_out=execution["timed_out"])
    failed = {(r.get("source"), r.get("shard")) for r in payload["failure_ledger"] if "source" in r}
    observed = {(row["source"], row["shard"]): row for row in summaries}
    coverage = []
    for s in range(len(plan["sources"])):
        for n in range(len(plan["shards"])):
            row = observed.get((s, n))
            coverage.append({"source": s, "shard": n, "call_artifact_id": row["call_artifact_id"] if row else None,
                             "state": "unobserved" if row is None else "completed" if row["status"] == "ok" and (s, n) not in failed else "incomplete"})
    payload.update(plan_artifact_id=plan_id, execution_artifact_id=execution_id,
                   execution_provenance={"schema": PROVENANCE_SCHEMA, "scope": SCOPE,
                       "plan_instance_id": binding["plan_instance_id"], "session_id": binding["session_id"],
                       "call_artifact_ids": execution["call_artifact_ids"], "calls": summaries, "coverage": coverage,
                       "coverage_scope": "declared_source_windows_and_field_shards",
                       "coverage_complete": not execution["cancelled"] and not execution["timed_out"]
                           and all(row["state"] == "completed" for row in coverage)})
    return payload


def metadata(record):
    """Public cached readback never includes captured callback bodies."""
    payload = record["payload"]
    common = {"schema": payload["schema"], "scope": SCOPE, "plan_artifact_id": payload["plan_artifact_id"],
              "run_identity_sha256": payload["run_identity_sha256"], "execution_binding": payload["execution_binding"]}
    if record["action"] == "mine_call":
        value = payload["observation"]
        return {**common, "call_id": value["call_id"], "source": value["source"], "shard": value["shard"],
                "duration_ms": value["duration_ms"], "observation_sha256": digest(wire(value)),
                "capture_limited": value["capture_limited"], "derived": payload["derived"]}
    return {**common, "call_artifact_ids": payload["call_artifact_ids"], "cancelled": payload["cancelled"], "timed_out": payload["timed_out"]}
