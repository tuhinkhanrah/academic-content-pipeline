import unittest
import tempfile
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PIL import Image
import httpx
from google import genai
from google.genai import errors, types

from academic_content_pipeline.ai_communicators import (
    AgentSessionBackend, BatchAPIBackend, ContextChatBackend, ImageAttachment,
    MultimodalBatch, RemoteSandboxBackend, SingleShotBackend, create_genai_client,
)


class InteractionLoggingTests(unittest.TestCase):
    @patch("academic_content_pipeline.ai_communicators.genai.Client")
    def test_genai_client_uses_v1beta_api(self, client_factory):
        create_genai_client("test")
        http_options = client_factory.call_args.kwargs["http_options"]
        self.assertEqual(http_options.api_version, "v1beta")

    def test_precount_serializes_through_real_sdk_developer_api(self):
        requests = []

        def transport(request):
            requests.append(json.loads(request.content))
            return httpx.Response(200, json={"totalTokens": 42})

        client = genai.Client(
            api_key="test",
            http_options=types.HttpOptions(client_args={"transport": httpx.MockTransport(transport)}),
        )
        backend = AgentSessionBackend(client=client, model_name="test", attempt_limit=1)
        with patch.object(client.interactions, "create", return_value=SimpleNamespace(
            output_text="answer", usage=SimpleNamespace(total_input_tokens=43)
        )), self.assertLogs("academic_content_pipeline", level="INFO") as logs:
            backend.generate(
                "rules", MultimodalBatch(text="prompt", images=[
                    ImageAttachment("fig", Image.new("RGB", (2, 2)))
                ]), purpose="SDK test"
            )
        self.assertEqual(requests[0]["contents"][0]["parts"][0]["text"], "rules")
        self.assertIn("inlineData", requests[0]["contents"][1]["parts"][0])
        self.assertEqual(requests[0]["contents"][1]["parts"][1]["text"], "prompt")
        self.assertIn("42 tokens", "\n".join(logs.output))

    def test_single_shot_counts_prompt_and_logs_actual_usage(self):
        requests = []
        models = SimpleNamespace(
            count_tokens=lambda **kwargs: requests.append(kwargs) or SimpleNamespace(total_tokens=101),
            generate_content=lambda **kwargs: SimpleNamespace(
                text="answer", usage_metadata=types.GenerateContentResponseUsageMetadata(
                    prompt_token_count=103, candidates_token_count=7, total_token_count=115,
                    thoughts_token_count=5, cached_content_token_count=0,
                )
            ),
        )
        backend = SingleShotBackend(client=SimpleNamespace(models=models), model_name="model", attempt_limit=1)
        with tempfile.TemporaryDirectory() as temporary_directory:
            image = Path(temporary_directory) / "diagram.png"
            Image.new("RGB", (2, 2)).save(image)
            batch = MultimodalBatch(text="prompt", images=[ImageAttachment("fig", image)])
            with self.assertLogs("academic_content_pipeline", level="INFO") as logs:
                self.assertEqual(backend.generate("rules", batch, purpose="paper"), "answer")
            requests[0]["contents"][1][2].close()
        self.assertEqual(requests[0]["model"], "model")
        self.assertEqual(requests[0]["contents"][0], ["rules"])
        self.assertEqual(requests[0]["contents"][1][0], "prompt")
        self.assertIsInstance(requests[0]["contents"][1][2], Image.Image)
        messages = "\n".join(logs.output)
        self.assertIn("101 tokens", messages)
        self.assertIn("input=103, output=7, total=115, thinking=5, cached=0", messages)
        self.assertIn("tool_input=unavailable", messages)

    def test_chat_counts_retained_history_and_marks_missing_usage(self):
        counts = []
        history = [types.Content(role="user", parts=[types.Part.from_text(text="previous")])]
        chat = SimpleNamespace(
            get_history=lambda: history,
            send_message=lambda **kwargs: SimpleNamespace(text="answer"),
        )
        client = SimpleNamespace(
            chats=SimpleNamespace(create=lambda **kwargs: chat),
            models=SimpleNamespace(count_tokens=lambda **kwargs: counts.append(kwargs) or SimpleNamespace(total_tokens=42)),
        )
        backend = ContextChatBackend(client=client, attempt_limit=1)
        with self.assertLogs("academic_content_pipeline", level="INFO") as logs:
            backend.generate("rules", "new", purpose="chat")
        self.assertEqual(counts[0]["contents"], [["rules"]] + history + [["new"]])
        self.assertIn("input=unavailable, output=unavailable, total=unavailable", "\n".join(logs.output))

    def test_agent_counts_images_and_reports_interaction_usage(self):
        counts = []
        requests = []
        usage = SimpleNamespace(
            total_input_tokens=20, total_output_tokens=3, total_tokens=29,
            total_thought_tokens=4, total_cached_tokens=2, total_tool_use_tokens=2,
        )
        client = SimpleNamespace(
            models=SimpleNamespace(count_tokens=lambda **kwargs: counts.append(kwargs) or SimpleNamespace(total_tokens=18)),
            interactions=SimpleNamespace(create=lambda **kwargs: requests.append(kwargs) or SimpleNamespace(
                output_text="result", environment_id="env", id="turn", usage=usage
            )),
        )
        backend = AgentSessionBackend(client=client, model_name="model", attempt_limit=1)
        image = Image.new("RGB", (2, 2))
        batch = MultimodalBatch(text="prompt", images=[ImageAttachment("fig", image)])
        with self.assertLogs("academic_content_pipeline", level="INFO") as logs:
            backend.generate("rules", batch, purpose="reference")
            backend.generate("rules", batch, purpose="next")
        self.assertEqual(counts[0]["contents"][0], ["rules"])
        self.assertEqual(counts[1]["contents"][0], ["rules"])
        self.assertEqual(requests[0]["system_instruction"], "rules")
        self.assertEqual(requests[1]["system_instruction"], "rules")
        self.assertEqual(requests[1]["previous_interaction_id"], "turn")
        self.assertIsNotNone(counts[0]["contents"][1][0].inline_data.data)
        self.assertEqual(counts[0]["contents"][1][1], "prompt")
        messages = "\n".join(logs.output)
        self.assertIn("agent history, tools and internal instructions excluded", messages)
        self.assertIn("input=20, output=3, total=29, thinking=4, cached=2, tool_input=2", messages)

    def test_agent_resets_history_when_system_instruction_changes(self):
        requests = []
        client = SimpleNamespace(interactions=SimpleNamespace(
            create=lambda **kwargs: requests.append(kwargs) or SimpleNamespace(
                output_text="result", id="turn"
            )
        ))
        backend = AgentSessionBackend(client=client, attempt_limit=1)
        backend.generate("first rules", "first")
        backend.generate("new rules", "second")
        self.assertNotIn("previous_interaction_id", requests[1])
        self.assertEqual(requests[1]["system_instruction"], "new rules")

    def test_agent_code_execution_is_opt_in_and_reports_missing_execution(self):
        requests = []
        client = SimpleNamespace(interactions=SimpleNamespace(
            create=lambda **kwargs: requests.append(kwargs) or SimpleNamespace(output_text="result")
        ))
        backend = AgentSessionBackend(client=client, attempt_limit=1)
        with self.assertLogs("academic_content_pipeline", level="WARNING") as logs:
            backend.generate("rules", "prompt", use_code_execution=True)
        self.assertEqual(requests[0]["tools"], [{"type": "code_execution"}])
        self.assertIn("No code execution call and result were both visible", "\n".join(logs.output))
        backend.generate("rules", "next")
        self.assertNotIn("tools", requests[1])

    def test_agent_reset_deletes_existing_environment_before_new_session(self):
        deleted = []
        requests = []
        interactions = iter([
            SimpleNamespace(output_text="first", environment_id="env-1", id="turn-1"),
            SimpleNamespace(output_text="second", environment_id="env-2", id="turn-2"),
        ])
        client = SimpleNamespace(
            interactions=SimpleNamespace(
                create=lambda **kwargs: requests.append(kwargs) or next(interactions),
            ),
            environments=SimpleNamespace(
                delete=lambda **kwargs: deleted.append(kwargs),
            ),
        )
        backend = AgentSessionBackend(client=client, attempt_limit=1)

        backend.generate("first rules", "first")
        backend.generate("second rules", "second", reset_session=True)

        self.assertEqual(deleted, [{"id": "env-1", "api_version": "v1alpha"}])
        self.assertEqual(backend.environment_id, "env-2")
        self.assertEqual(backend.last_interaction_id, "turn-2")
        self.assertNotIn("previous_interaction_id", requests[1])

    def test_agent_reset_restarts_interval_counter_for_review_fix_session(self):
        requests = []
        client = SimpleNamespace(
            interactions=SimpleNamespace(
                create=lambda **kwargs: requests.append(kwargs) or SimpleNamespace(
                    output_text="ok", environment_id="env", id=f"turn-{len(requests)}"
                ),
            ),
            environments=SimpleNamespace(delete=lambda **kwargs: None),
        )
        backend = AgentSessionBackend(client=client, attempt_limit=1, context_reset_interval=7)
        backend.generate("generation rules", "draft")
        backend.generate("review-fix rules", "initial review", reset_session=True)
        for index in range(6):
            backend.generate("review-fix rules", f"follow-up {index}", reset_session=False)
        self.assertNotIn("previous_interaction_id", requests[1])
        self.assertEqual(
            [req["previous_interaction_id"] for req in requests[2:]],
            [f"turn-{i}" for i in range(2, 8)],
        )

    def test_agent_does_not_retry_bad_request(self):
        class InteractionBadRequest(Exception):
            status_code = 400

        for error in (
            InteractionBadRequest("invalid request"),
            errors.ClientError(400, {"error": {"message": "invalid request"}}),
        ):
            with self.subTest(error=type(error).__name__):
                requests = []

                def create(**kwargs):
                    requests.append(kwargs)
                    raise error

                backend = AgentSessionBackend(
                    client=SimpleNamespace(interactions=SimpleNamespace(create=create)),
                    attempt_limit=3,
                    retry_delay=0,
                )
                with self.assertRaises(type(error)):
                    backend.generate("rules", "prompt")
                self.assertEqual(len(requests), 1)

    def test_agent_serializes_instruction_on_continuation_with_real_sdk(self):
        requests = []

        def transport(request):
            requests.append(json.loads(request.content))
            return httpx.Response(400, json={
                "error": {"message": "invalid request", "code": "invalid_request"}
            })

        client = genai.Client(
            api_key="test",
            http_options=types.HttpOptions(client_args={"transport": httpx.MockTransport(transport)}),
        )
        backend = AgentSessionBackend(client=client, model_name="model", attempt_limit=3, retry_delay=0)
        backend.last_interaction_id = "previous-turn"
        backend.active_system_instruction = "rules"
        with patch("academic_content_pipeline.ai_communicators._log_token_count"), \
             self.assertRaisesRegex(Exception, "invalid request"):
            backend.generate("rules", "prompt")
        self.assertEqual(len(requests), 1)
        self.assertEqual(requests[0]["previous_interaction_id"], "previous-turn")
        self.assertEqual(requests[0]["system_instruction"], "rules")

    def test_count_failure_is_explicit_and_does_not_prevent_generation(self):
        def count(**kwargs):
            raise ValueError("count unavailable")
        client = SimpleNamespace(
            models=SimpleNamespace(count_tokens=count, generate_content=lambda **kwargs: SimpleNamespace(
                text="answer", usage_metadata=None
            ))
        )
        backend = SingleShotBackend(client=client, attempt_limit=1)
        with self.assertLogs("academic_content_pipeline", level="INFO") as logs:
            self.assertEqual(backend.generate("rules", "prompt", purpose="test"), "answer")
        messages = "\n".join(logs.output)
        self.assertIn("unavailable (ValueError: count unavailable)", messages)
        self.assertIn("input=unavailable", messages)

    def test_batch_reads_nested_dictionary_usage(self):
        inline = {"response": {
            "candidates": [{"content": {"parts": [{"text": "result"}]}}],
            "usageMetadata": {"promptTokenCount": 13, "candidatesTokenCount": 4, "totalTokenCount": 17},
        }}
        batches = SimpleNamespace(
            create=lambda **kwargs: SimpleNamespace(name="job"),
            get=lambda **kwargs: SimpleNamespace(state="JOB_STATE_SUCCEEDED", dest=SimpleNamespace(inlined_responses=[inline])),
            delete=lambda **kwargs: SimpleNamespace(done=True),
        )
        client = SimpleNamespace(
            batches=batches,
            models=SimpleNamespace(count_tokens=lambda **kwargs: SimpleNamespace(total_tokens=12)),
        )
        backend = BatchAPIBackend(client=client, attempt_limit=1)
        with self.assertLogs("academic_content_pipeline", level="INFO") as logs:
            self.assertEqual(backend.generate("rules", "request", purpose="batch"), "result")
        self.assertIn("input=13, output=4, total=17", "\n".join(logs.output))

    def test_remote_marks_precount_unavailable_and_logs_provider_usage(self):
        interaction = SimpleNamespace(
            output_text="result", environment_id="env",
            usage={"total_input_tokens": 10, "total_output_tokens": 5, "total_tokens": 17},
        )
        backend = RemoteSandboxBackend(
            client=SimpleNamespace(
                interactions=SimpleNamespace(create=lambda **kwargs: interaction),
                environments=SimpleNamespace(delete=lambda **kwargs: None),
            ),
            bucket_name="bucket", attempt_limit=1,
        )
        with patch.object(backend, "get_gcloud_access_token", return_value="token"), \
             patch.object(backend, "download_from_gcs"), \
             self.assertLogs("academic_content_pipeline", level="INFO") as logs:
            self.assertEqual(backend.generate("rules", "request", output_filename="not-present-unit-test.xml"), "result")
        messages = "\n".join(logs.output)
        self.assertIn("remote agent model is not specified", messages)
        self.assertIn("input=10, output=5, total=17", messages)

    def test_agent_close_uses_v1alpha_and_reports_cleanup_failure(self):
        requests = []
        client = genai.Client(
            api_key="test",
            http_options=types.HttpOptions(
                api_version="v1beta",
                client_args={"transport": httpx.MockTransport(
                    lambda request: requests.append(request) or httpx.Response(200, json={})
                )},
            ),
        )
        backend = AgentSessionBackend(client=client, environment_id="env-1")
        backend.close()
        self.assertEqual(requests[0].method, "DELETE")
        self.assertEqual(requests[0].url.path, "/v1alpha/environments/env-1")
        self.assertIsNone(backend.environment_id)
        backend.environment_id = "env-2"
        with patch.object(client.environments, "delete", side_effect=RuntimeError("unavailable")):
            with self.assertRaisesRegex(RuntimeError, "env-2"):
                backend.close()
        self.assertEqual(backend.environment_id, "env-2")

    def test_remote_deletes_every_created_environment_on_retry(self):
        deleted = []
        interactions = iter([
            SimpleNamespace(output_text="one", environment_id="env-1"),
            SimpleNamespace(output_text="two", environment_id="env-2"),
        ])
        client = SimpleNamespace(
            interactions=SimpleNamespace(create=lambda **kwargs: next(interactions)),
            environments=SimpleNamespace(delete=lambda **kwargs: deleted.append(kwargs)),
        )
        backend = RemoteSandboxBackend(client=client, bucket_name="bucket", attempt_limit=2, retry_delay=0)
        with patch.object(backend, "get_gcloud_access_token", return_value="token"), \
             patch.object(backend, "download_from_gcs", side_effect=[RuntimeError("download failed"), None]):
            self.assertEqual(backend.generate("rules", "request", output_filename="not-present-unit-test.xml"), "two")
        self.assertEqual(deleted, [
            {"id": "env-1", "api_version": "v1alpha"},
            {"id": "env-2", "api_version": "v1alpha"},
        ])
        self.assertIsNone(backend.last_environment_id)

    def test_agent_logs_purpose_for_each_attempt_without_sending_metadata(self):
        requests = []

        def create(**kwargs):
            requests.append(kwargs)
            if len(requests) == 1:
                raise RuntimeError("temporary error")
            return SimpleNamespace(
                output_text="result", environment_id="env-1", id="turn-1"
            )

        client = SimpleNamespace(interactions=SimpleNamespace(create=create))
        backend = AgentSessionBackend(client=client, attempt_limit=2, retry_delay=0)
        with self.assertLogs("academic_content_pipeline", level="INFO") as logs:
            response = backend.generate(
                system_instruction="instructions",
                contents="request",
                purpose="plan chapter question allocations for Physics",
            )
        self.assertEqual(response, "result")
        messages = "\n".join(logs.output)
        self.assertIn("plan chapter question allocations for Physics (attempt 1/2", messages)
        self.assertIn("plan chapter question allocations for Physics (attempt 2/2", messages)
        self.assertEqual(len(requests), 2)
        self.assertTrue(all("purpose" not in request for request in requests))


if __name__ == "__main__":
    unittest.main()
