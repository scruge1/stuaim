"""Observation admission and mutation checks using explicitly scripted records.

The registered-tool native fixture separately proves that production callbacks
create these records. These Python tests do not attest a real model invocation.
"""
import copy
import json
import unittest
import uuid

from harness import research_consensus as consensus
from harness import research_observation as observations
from harness import research_runtime as runtime
import test_research_mining as fixture


class ObservationTests(unittest.TestCase):
    setUp = fixture.MiningRuntimeTests.setUp
    tearDown = fixture.MiningRuntimeTests.tearDown
    observation = fixture.MiningRuntimeTests.observation
    observe = fixture.MiningRuntimeTests.observe
    finish = fixture.MiningRuntimeTests.finish

    def plan(self, **extra):
        return self.runtime.execute({**self.request, **extra})

    def finish_calls(self, plan, ids, **extra):
        return self.runtime.execute({"action": "mine_finish", **self.common,
            "plan_artifact_id": plan["plan_artifact_id"], "call_artifact_ids": ids, **extra})

    def validate(self, result):
        return consensus.validate_mine(self.store, result["artifact_id"], runtime.digest((self.project / ".icm/project.json").read_bytes()))

    def alter(self, key, mutate):
        record = copy.deepcopy(self.store.get(key))
        mutate(record)
        return {"artifact_id": self.store.put(record)}

    def change_payload(self, observation, change):
        row = observation["payloads"][0]
        payload = json.loads(row["payload_json"])
        change(payload)
        row["payload_json"] = runtime.wire(payload).decode()
        row["sha256"] = runtime.digest(row["payload_json"].encode())

    def test_plan_instances_bind_session_without_changing_stable_cache_identity(self):
        first, second = self.plan(), self.plan()
        self.assertEqual(first["run_identity_sha256"], second["run_identity_sha256"])
        self.assertNotEqual(first["plan_artifact_id"], second["plan_artifact_id"])
        self.assertNotEqual(first["execution_binding"]["plan_instance_id"], second["execution_binding"]["plan_instance_id"])
        self.assertIn("owner_source_sha256", first["execution_binding"])
        call = self.observe(first)
        with self.assertRaisesRegex(ValueError, "another plan"):
            self.finish_calls(second, [call["artifact_id"]])
        with self.assertRaisesRegex(ValueError, "another native session"):
            self.runtime.execute({"action": "mine_observe", **self.common, "session_id": "another-session",
                "plan_artifact_id": first["plan_artifact_id"], "observation": self.observation(first)})

    def test_duplicate_calls_and_slots_cannot_fill_missing_coverage(self):
        plan = self.plan(extraction_schema=["count"] + ["field" + str(i) for i in range(8)])
        first = self.observe(plan)
        with self.assertRaisesRegex(ValueError, "repeated"):
            self.finish_calls(plan, [first["artifact_id"], first["artifact_id"]])
        another = self.observe(plan)
        with self.assertRaisesRegex(ValueError, "Repeated mining slot"):
            self.finish_calls(plan, [first["artifact_id"], another["artifact_id"]])
        partial = self.finish_calls(plan, [first["artifact_id"]])
        payload = self.validate(partial)[1]
        self.assertFalse(payload["execution_provenance"]["coverage_complete"])
        self.assertEqual([r["state"] for r in payload["execution_provenance"]["coverage"]], ["completed", "unobserved"])
        self.assertEqual(payload["failure_ledger"][0]["status"], "not_attempted")

    def test_entire_result_is_rederived_even_when_forged_claim_still_has_a_real_quote(self):
        result = self.finish(self.plan())
        self.validate(result)
        changes = [lambda p: p["claims"][0].update(claim="An unsupported interpretation of seven trees."),
                   lambda p: p["claims"].clear(),
                   lambda p: p.update(dropped_background_claims=1),
                   lambda p: p.pop("execution_provenance"),
                   lambda p: p.pop("execution_artifact_id"),
                   lambda p: p["execution_provenance"]["call_artifact_ids"].clear(),
                   lambda p: p.update(host_observed=True)]
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.validate(self.alter(result["artifact_id"], lambda d: change(d["payload"])))

    def test_settlement_reference_and_cancellation_are_part_of_rederivation(self):
        first = self.finish(self.plan(), cancelled=True)
        original = self.store.get(first["artifact_id"])["payload"]
        second = self.finish(self.plan())
        foreign = self.store.get(second["artifact_id"])["payload"]["execution_artifact_id"]
        with self.assertRaises(ValueError):
            self.validate(self.alter(first["artifact_id"], lambda d: d["payload"].update(execution_artifact_id=foreign)))
        changed = self.alter(original["execution_artifact_id"], lambda d: d["payload"].update(cancelled=False))["artifact_id"]
        with self.assertRaisesRegex(ValueError, "complete call rederivation"):
            self.validate(self.alter(first["artifact_id"], lambda d: d["payload"].update(execution_artifact_id=changed)))

    def test_result_resume_revalidates_calls_and_preserves_original_call_count(self):
        result = self.finish(self.plan())
        before = len(list(self.store.directory.iterdir()))
        resumed = self.runtime.execute({**self.request, "resume_artifact_id": result["artifact_id"]})
        self.assertEqual(resumed["cached_result"]["artifact_id"], result["artifact_id"])
        self.assertEqual(len(list(self.store.directory.iterdir())), before)
        changed = self.alter(result["artifact_id"], lambda d: d["payload"]["claims"][0].update(claim="Changed after execution"))
        with self.assertRaisesRegex(ValueError, "complete call rederivation"):
            self.runtime.execute({**self.request, "resume_artifact_id": changed["artifact_id"]})

    def test_call_record_fields_cannot_be_relabelled_after_observation(self):
        plan = self.plan()
        call = self.observe(plan)
        for change in (lambda d: d["payload"]["derived"].update(transport_attempts=0),
                       lambda d: d["payload"]["observation"]["result"]["content"][0].update(text='{"claims":[]}'),
                       lambda d: d["payload"]["input_binding"].update(input_text_sha256="0" * 64)):
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, "rederivation"):
                changed = self.alter(call["artifact_id"], change)
                self.finish_calls(plan, [changed["artifact_id"]])

    def test_historical_artifact_stays_readable_but_cannot_gain_observed_resume_authority(self):
        plan = self.plan()
        plan_record = copy.deepcopy(self.store.get(plan["plan_artifact_id"]))
        plan_record["payload"].pop("execution_binding")
        plan_record.pop("session_id")
        legacy_plan_id = self.store.put(plan_record)
        response, _ = observations.derive_response(self.observation(plan), plan)
        payload = fixture.m.finish(plan_record["payload"], [response])
        payload["plan_artifact_id"] = legacy_plan_id
        legacy = self.store.put({**plan_record, "action": "mine", "payload": payload})
        cached = self.runtime.execute({"action": "read", "selection": self.selection, "artifact_id": legacy})
        self.assertEqual(cached["execution_observation"], "historical_unobserved")
        self.assertFalse(cached["observed_coverage_complete"])
        scored = consensus.score(self.store, [legacy], plan_record["identity_sha256"])
        self.assertTrue(scored["coverage_complete"])
        self.assertFalse(scored["observed_coverage_complete"])
        with self.assertRaisesRegex(ValueError, "successful unchanged"):
            self.runtime.execute({**self.request, "resume_artifact_id": legacy})

    def test_private_finish_no_longer_admits_caller_status_and_text(self):
        plan = self.plan()
        with self.assertRaisesRegex(ValueError, "Unexpected mining request fields"):
            self.runtime.execute({"action": "mine_finish", **self.common, "plan_artifact_id": plan["plan_artifact_id"],
                                  "responses": [{"source": 0, "shard": 0, "status": "ok", "text": '{"claims":[]}'}]})

    def test_missing_transport_terminal_capture_or_matching_text_never_qualifies_coverage(self):
        changes = [lambda v: v.update(attempts=[]), lambda v: v.update(provider_events=[]),
                   lambda v: v.update(capture_limited=True),
                   lambda v: v["provider_events"][-1]["choices"][0].update(finish_reason=None),
                   lambda v: v["provider_events"][0]["choices"][0].update(content="different"),
                   lambda v: v["attempts"][0].update(status=None, content_type=None, outcome="pending"),
                   lambda v: v["provider_events"][-1].update(id="another-response"),
                   lambda v: v["result"].update(responseId="another-response")]
        for change in changes:
            with self.subTest(change=change):
                plan = self.plan()
                value = self.observation(plan)
                change(value)
                call = self.observe(plan, value)
                self.assertEqual(call["source_status"], "malformed")
                payload = self.validate(self.finish_calls(plan, [call["artifact_id"]]))[1]
                self.assertFalse(payload["complete"])
                self.assertFalse(payload["execution_provenance"]["coverage_complete"])

    def test_capture_schema_omits_credentials_headers_errors_and_model_authority_flags(self):
        plan = self.plan()
        changes = [lambda v: v.update(host_observed=True),
                   lambda v: v["attempts"][0].update(headers={"Authorization": "synthetic-must-not-be-retained"}),
                   lambda v: v["attempts"][0].update(route="http://user:password@127.0.0.1:1/v1?token=synthetic"),
                   lambda v: v["result"].update(errorMessage="synthetic-must-not-be-retained"),
                   lambda v: self.change_payload(v, lambda p: p.update(api_key="synthetic-must-not-be-retained"))]
        for change in changes:
            with self.subTest(change=change), self.assertRaises(ValueError):
                value = self.observation(plan)
                change(value)
                self.observe(plan, value)

    def test_recomputed_payload_digest_cannot_change_prompt_route_sampling_or_budget(self):
        changes = [lambda v: self.change_payload(v, lambda p: p.update(max_tokens=900)),
                   lambda v: self.change_payload(v, lambda p: p.update(max_completion_tokens=900)),
                   lambda v: self.change_payload(v, lambda p: p.update(temperature=0.9)),
                   lambda v: self.change_payload(v, lambda p: p.update(chat_template_kwargs={"enable_thinking": True})),
                   lambda v: self.change_payload(v, lambda p: p["messages"][-1].update(content="Different scope")),
                   lambda v: v["attempts"][0].update(url_sha256="0" * 64)]
        for change in changes:
            with self.subTest(change=change):
                plan = self.plan()
                value = self.observation(plan)
                change(value)
                call = self.observe(plan, value)
                self.assertEqual(call["source_status"], "malformed")

    def test_native_json_number_spelling_is_hashed_without_python_recanonicalization(self):
        plan = self.plan()
        value = self.observation(plan)
        payload = value["payloads"][0]
        text = payload["payload_json"][:-1] + ',"min_p":1e-7}'
        payload.update(payload_json=text, sha256=runtime.digest(text.encode()))
        self.assertNotEqual(runtime.wire(json.loads(text)).decode(), text)
        self.assertEqual(self.observe(plan, value)["source_status"], "ok")

    def test_reported_alias_is_preserved_but_conflicting_models_are_not_completion(self):
        plan = self.plan()
        value = self.observation(plan)
        for event in value["provider_events"]:
            event["model"] = "reported-checkpoint-alias"
        value["result"]["responseModel"] = "reported-checkpoint-alias"
        value["provider_events"][-1]["choices"][0]["finish_reason"] = "end"
        self.change_payload(value, lambda p: p.update(chat_template_kwargs={"enable_thinking": False, "preserve_thinking": True}))
        call = self.observe(plan, value)
        self.assertEqual(call["source_status"], "ok")
        derived = self.store.get(call["artifact_id"])["payload"]["derived"]
        self.assertEqual(derived["requested_model_id"], self.model["id"])
        self.assertEqual(derived["provider_reported_models"], ["reported-checkpoint-alias"])
        value["call_id"] = str(uuid.uuid4())
        value["provider_events"][-1]["model"] = "conflicting-model"
        self.assertEqual(self.observe(plan, value)["source_status"], "model_changed")

    def test_zero_claims_and_background_drops_are_not_discovery_success(self):
        for text, dropped in (('{"claims":[]}', 0), (json.dumps({"claims": [{"field": "count", "claim": "Seven trees.",
                "relevance": 1, "confidence": 0.9, "evidence_span": "seven trees"}]}), 1)):
            with self.subTest(dropped=dropped):
                plan = self.plan()
                call = self.observe(plan, self.observation(plan, text))
                payload = self.validate(self.finish_calls(plan, [call["artifact_id"]]))[1]
                self.assertTrue(payload["execution_provenance"]["coverage_complete"])
                self.assertEqual(payload["status"], "zero_claims")
                self.assertFalse(payload["complete"])
                self.assertEqual(payload["dropped_background_claims"], dropped)

    def test_all_retry_attempts_retained_and_pending_abort_does_not_claim_response(self):
        plan = self.plan()
        value = self.observation(plan)
        failed = {**value["attempts"][0], "status": None, "content_type": None, "outcome": "transport_error"}
        value["attempts"].insert(0, failed)
        call = self.observe(plan, value)
        self.assertEqual(call["source_status"], "ok")
        self.assertEqual(self.store.get(call["artifact_id"])["payload"]["derived"]["transport_attempts"], 2)
        value = self.observation(self.plan())
        value.update(outcome="cancelled", result=None, provider_events=[])
        value["attempts"][0].update(outcome="pending", status=None, content_type=None)
        other = self.plan()
        call = self.observe(other, value)
        self.assertEqual(call["source_status"], "cancelled")
        payload = self.validate(self.finish_calls(other, [call["artifact_id"]], cancelled=True))[1]
        self.assertFalse(payload["execution_provenance"]["coverage_complete"])

    def test_call_readback_exposes_metadata_without_callback_bodies(self):
        plan = self.plan()
        call = self.observe(plan)
        for view in ("text", "metadata"):
            result = self.runtime.execute({"action": "read", "selection": self.selection, "artifact_id": call["artifact_id"], "view": view})
            self.assertEqual(result["content_scope"], "sdk_call_observation_metadata_only")
            for body in ("payload_json", "provider_events", "seven trees", "user_prompt", "result"):
                self.assertNotIn(body, result["text"])
            self.assertLessEqual(len(runtime.wire(result)), runtime.MODEL_BYTES)


if __name__ == "__main__":
    unittest.main()
