#!/usr/bin/env python3
"""
ai_communicators.py - Pluggable AI Communication Backends.

Modes:
  1. ContextChatBackend   : Multi-turn Chat Session with rolling memory_span pruning.
  2. AgentSessionBackend  : Managed Agent Session with persistent environment_id.
  3. RemoteSandboxBackend : Remote Execution Sandbox with GCS staging & persistent output.
"""

import os
import io
import base64
import re
import time
import logging
import subprocess
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Union

from PIL import Image
import httpx
from google import genai
from google.genai import errors, types
from .prompt_sections import prompt_fragment

logger = logging.getLogger("academic_content_pipeline")


def _delete_environment(client: Any, environment_id: str) -> None:
    logger.info("Tearing down agent environment: %s", environment_id)
    try:
        client.environments.delete(id=environment_id, api_version="v1alpha")
    except Exception as exc:
        logger.exception("Failed to delete agent environment %s.", environment_id)
        raise RuntimeError(f"Failed to delete agent environment {environment_id}: {exc}") from exc
    logger.info("Deleted agent environment: %s", environment_id)


def _usage_value(value: Any, *names: str) -> Any:
    for name in names:
        result = value.get(name) if isinstance(value, dict) else getattr(value, name, None)
        if result is not None:
            return result
    return None


def _log_token_usage(response: Any, purpose: str, attempt: int) -> None:
    usage = _usage_value(response, "usage_metadata", "usageMetadata", "usage")
    fields = {
        "input": ("prompt_token_count", "promptTokenCount", "total_input_tokens"),
        "output": ("candidates_token_count", "candidatesTokenCount", "total_output_tokens"),
        "total": ("total_token_count", "totalTokenCount", "total_tokens"),
        "thinking": ("thoughts_token_count", "thoughtsTokenCount", "total_thought_tokens"),
        "cached": ("cached_content_token_count", "cachedContentTokenCount", "total_cached_tokens"),
        "tool_input": ("tool_use_prompt_token_count", "toolUsePromptTokenCount", "total_tool_use_tokens"),
    }
    counts = {name: _usage_value(usage, *keys) for name, keys in fields.items()}
    logger.info(
        "AI token usage after request: %s (attempt %s): %s",
        purpose, attempt,
        ", ".join(f"{name}={value if value is not None else 'unavailable'}" for name, value in counts.items()),
    )


def _log_token_count(
    client: Any, model: str, contents: Any, system_instruction: Optional[str],
    purpose: str, attempt: int, scope: str,
) -> None:
    models = getattr(client, "models", None)
    if models is None or not callable(getattr(models, "count_tokens", None)):
        logger.warning("AI input token count before request: %s (attempt %s): unavailable (count_tokens not supported).", purpose, attempt)
        return
    try:
        count_contents = list(contents)
        if system_instruction:
            count_contents.insert(0, [system_instruction])
        result = models.count_tokens(
            model=model,
            contents=count_contents,
        )
    except (errors.APIError, httpx.HTTPError, OSError, ValueError, TypeError) as exc:
        logger.warning(
            "AI input token count before request: %s (attempt %s): unavailable (%s: %s).",
            purpose, attempt, type(exc).__name__, exc,
        )
        return
    count = _usage_value(result, "total_tokens", "totalTokens")
    if count is None:
        logger.warning("AI input token count before request: %s (attempt %s): unavailable (empty count).", purpose, attempt)
        return
    logger.info(
        "AI input token count before request: %s (attempt %s): %s tokens "
        "(estimate: %s; system text counted as message if present).",
        purpose, attempt, count, scope,
    )


def _interaction_count_contents(multimodal_input: List[Dict[str, Any]]) -> List[Any]:
    parts: List[Any] = []
    for item in multimodal_input:
        if item.get("type") == "text":
            parts.append(item["text"])
        elif item.get("type") == "image":
            parts.append(types.Part.from_bytes(
                data=base64.b64decode(item["data"]), mime_type=item["mime_type"]
            ))
    return parts


def create_genai_client(api_key: Optional[str] = None) -> Optional[genai.Client]:
    """Create a client only when a real API key is available.

    A missing key is valid during object construction for tests or dry runs, but
    real generation must fail with a clear error when the backend is used.
    """
    resolved_api_key = api_key or os.environ.get("GEMINI_API_KEY")
    if not resolved_api_key:
        return None
    return genai.Client(
        api_key=resolved_api_key,
        http_options=types.HttpOptions(api_version="v1beta"),
    )


@dataclass
class ImageAttachment:
    """Represents an isolated diagram or image attachment for a prompt batch."""

    reference_id: str
    source: Any  # Path, PIL.Image.Image, or str file path
    mime_type: str = "image/png"

    def to_pil_image(self) -> Optional[Image.Image]:
        if isinstance(self.source, Image.Image):
            return self.source
        elif isinstance(self.source, (str, Path)):
            p = Path(self.source)
            if p.exists():
                try:
                    return Image.open(p)
                except Exception as e:
                    logger.warning(f"Could not open image {p}: {e}")
        return None

    def to_bytes(self) -> Optional[bytes]:
        if isinstance(self.source, Image.Image):
            buf = io.BytesIO()
            self.source.save(buf, format="PNG")
            return buf.getvalue()
        elif isinstance(self.source, (str, Path)):
            p = Path(self.source)
            if p.exists():
                return p.read_bytes()
        return None

    def to_base64(self) -> Optional[str]:
        data = self.to_bytes()
        if data is not None:
            return base64.b64encode(data).decode("utf-8")
        return None


@dataclass
class MultimodalBatch:
    """
    Encapsulates a clean, structured payload of text and image attachments
    for a specific batch of pages or task prompt.
    """

    text: str = ""
    images: List[ImageAttachment] = field(default_factory=list)
    page_range: Optional[Tuple[int, int]] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_contents(cls, contents: Any) -> "MultimodalBatch":
        """Normalizes mixed content input into a structured multimodal batch."""
        if isinstance(contents, MultimodalBatch):
            return contents

        if isinstance(contents, str):
            return cls(text=contents)

        if not isinstance(contents, (list, tuple)):
            return cls(text=str(contents))

        text_parts: List[str] = []
        images: List[ImageAttachment] = []
        pending_ref_id: Optional[str] = None

        for item in contents:
            if isinstance(item, str):
                if item.startswith("Diagram reference ID: "):
                    pending_ref_id = item.replace("Diagram reference ID: ", "").strip()
                else:
                    text_parts.append(item)
            elif isinstance(item, (Image.Image, Path)):
                ref_id = pending_ref_id or f"img-{len(images)}"
                images.append(ImageAttachment(reference_id=ref_id, source=item))
                pending_ref_id = None
            elif isinstance(item, ImageAttachment):
                images.append(item)
            elif isinstance(item, dict) and "data" in item:
                text_parts.append(str(item))

        return cls(
            text="\n\n".join(text_parts),
            images=images,
        )

    def to_chat_contents(self) -> List[Any]:
        """Converts to the list format expected by Gemini Chat SDK (text + PIL Images)."""
        chat_contents: List[Any] = []
        if self.text:
            chat_contents.append(self.text)
        for img_att in self.images:
            chat_contents.append(f"Diagram reference ID: {img_att.reference_id}")
            pil_img = img_att.to_pil_image()
            if pil_img is not None:
                chat_contents.append(pil_img)
        return chat_contents

    def to_agent_multimodal_input(self) -> List[Dict[str, Any]]:
        """Converts to the dictionary list expected by Gemini Agent interactions."""
        multimodal_input: List[Dict[str, Any]] = []
        for img_att in self.images:
            b64_img = img_att.to_base64()
            if b64_img:
                multimodal_input.append({
                    "type": "image",
                    "data": b64_img,
                    "mime_type": img_att.mime_type or "image/png",
                })
        if self.text:
            multimodal_input.append({"type": "text", "text": self.text})
        return multimodal_input

    def to_remote_input(self, execution_prompt: str) -> List[Dict[str, Any]]:
        """Converts to the remote sandbox input format."""
        remote_input: List[Dict[str, Any]] = [{"type": "text", "text": execution_prompt}]
        for img_att in self.images:
            b64_img = img_att.to_base64()
            if b64_img:
                remote_input.append({
                    "type": "image",
                    "data": b64_img,
                    "mime_type": img_att.mime_type or "image/png",
                })
        return remote_input


class BaseAICommunicator(ABC):
    """Abstract Base Class for all AI Communication Backends."""

    def __init__(
        self,
        client: Optional[genai.Client] = None,
        model_name: str = "gemini-flash-latest",
        temperature: float = 0.1,
        verbose: bool = False,
    ):
        self.client = client if client is not None else create_genai_client()
        self.model_name = model_name
        self.temperature = temperature
        self.verbose = verbose

    @abstractmethod
    def generate(
        self,
        system_instruction: str,
        contents: Union[MultimodalBatch, List[Any], str],
        **kwargs,
    ) -> str:
        """Send content to the model/agent. The optional purpose keyword labels logs."""
        pass

    def close(self) -> None:
        """Optional cleanup lifecycle hook for communicators."""
        pass

    @staticmethod
    def strip_code_fences(text: str) -> str:
        """Extracts content from markdown code fences if present."""
        match = re.search(r"```(?:xml|html|tex|latex|json)?\s*\n(.*?)\n```", text, re.DOTALL)
        if match:
            return match.group(1).strip()
        return text.strip()


# =======================================================================
# 1. Mode: With Context (Rolling Chat Session)
# =======================================================================

class ContextChatBackend(BaseAICommunicator):
    """
    Manages a stateful Gemini Chat Session with a configurable sliding window (memory_span).
    Prunes older messages when the history exceeds 2 * memory_span messages.
    """

    def __init__(
        self,
        client: Optional[genai.Client] = None,
        model_name: str = "gemini-flash-latest",
        temperature: float = 0.1,
        memory_span: int = 3,
        attempt_limit: int = 5,
        retry_delay: float = 4.0,
        verbose: bool = False,
    ):
        super().__init__(client=client, model_name=model_name, temperature=temperature, verbose=verbose)
        self.memory_span = memory_span
        self.attempt_limit = attempt_limit
        self.retry_delay = retry_delay
        self.chat_session: Optional[Any] = None
        self.active_system_instruction: Optional[str] = None

    def _build_chat_config(self, system_instruction: str) -> types.GenerateContentConfig:
        return types.GenerateContentConfig(
            system_instruction=system_instruction,
            temperature=self.temperature,
            automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
        )

    def _prune_history_if_needed(self):
        """Trims chat history to retain only the last `memory_span` user-model turns."""
        if not self.chat_session or self.memory_span <= 0:
            return

        try:
            history = self.chat_session.get_history()
            max_messages = self.memory_span * 2
            if len(history) > max_messages:
                trimmed = history[-max_messages:]
                while trimmed and getattr(trimmed[0], "role", "") != "user":
                    trimmed.pop(0)

                self.chat_session = self.client.chats.create(
                    model=self.model_name,
                    history=trimmed,
                    config=self._build_chat_config(self.active_system_instruction or ""),
                )
                logger.info(f"🔄 Pruned chat history to last {len(trimmed)} messages.")
        except Exception as e:
            logger.warning(f"Failed to prune chat history: {e}")

    def generate(
        self,
        system_instruction: str,
        contents: Union[MultimodalBatch, List[Any], str],
        reset_session: bool = False,
        **kwargs,
    ) -> str:
        batch = MultimodalBatch.from_contents(contents)
        purpose = kwargs.get("purpose", "unspecified request")

        if reset_session or not self.chat_session or self.active_system_instruction != system_instruction:
            self.active_system_instruction = system_instruction
            self.chat_session = self.client.chats.create(
                model=self.model_name,
                config=self._build_chat_config(system_instruction),
            )

        self._prune_history_if_needed()

        chat_message = batch.to_chat_contents()

        for attempt in range(1, self.attempt_limit + 1):
            try:
                logger.info("💬 Chat generation: %s (attempt %s/%s)...", purpose, attempt, self.attempt_limit)
                try:
                    history = self.chat_session.get_history()
                except (AttributeError, TypeError, ValueError) as exc:
                    logger.warning("AI input token count before request: %s (attempt %s): unavailable (chat history: %s).", purpose, attempt, exc)
                else:
                    _log_token_count(
                        self.client, self.model_name, list(history) + [chat_message],
                        system_instruction, purpose, attempt, "system, retained chat history and current message",
                    )
                response = self.chat_session.send_message(message=chat_message)
                _log_token_usage(response, purpose, attempt)
                if response and response.text:
                    return self.strip_code_fences(response.text)
                else:
                    logger.warning(f"Empty response received on attempt {attempt}.")
                    return str()
            except Exception as e:
                logger.warning("AI token usage after request: %s (attempt %s): unavailable (request failed).", purpose, attempt)
                err_str = str(e)
                if "429" in err_str or "503" in err_str or "Quota exceeded" in err_str:
                    match = re.search(r"retry in (\d+(?:\.\d+)?)s", err_str, re.IGNORECASE)
                    suggested_delay = float(match.group(1)) + 2.0 if match else max(self.retry_delay * (2 ** (attempt - 1)), 25.0)
                    logger.warning(
                        "⚠️ Rate/Quota limit hit. Raw Gemini error: %s. Sleeping %.1fs before retry (attempt %s/%s)...",
                        err_str,
                        suggested_delay,
                        attempt,
                        self.attempt_limit,
                    )
                    time.sleep(suggested_delay)
                elif attempt < self.attempt_limit:
                    logger.warning(f"Chat API error (attempt {attempt}/{self.attempt_limit}): {e}")
                    time.sleep(self.retry_delay * attempt)
                else:
                    raise

        raise RuntimeError("Chat generation failed after reaching max attempts.")


# =======================================================================
# 2. Mode: With Agent (Managed Environment Session)
# =======================================================================

class SingleShotBackend(BaseAICommunicator):
    """Runs a single, stateless multimodal generation call without chat history."""

    def __init__(
        self,
        client: Optional[genai.Client] = None,
        model_name: str = "gemini-flash-latest",
        temperature: float = 0.1,
        attempt_limit: int = 5,
        retry_delay: float = 4.0,
        verbose: bool = False,
    ):
        super().__init__(client=client, model_name=model_name, temperature=temperature, verbose=verbose)
        self.attempt_limit = attempt_limit
        self.retry_delay = retry_delay

    def generate(
        self,
        system_instruction: str,
        contents: Union[MultimodalBatch, List[Any], str],
        **kwargs,
    ) -> str:
        batch = MultimodalBatch.from_contents(contents)
        purpose = kwargs.get("purpose", "unspecified request")
        prompt_contents = batch.to_chat_contents()

        for attempt in range(1, self.attempt_limit + 1):
            try:
                logger.info("⚡ Single-shot generation: %s (attempt %s/%s)...", purpose, attempt, self.attempt_limit)
                _log_token_count(self.client, self.model_name, [prompt_contents], system_instruction, purpose, attempt, "system and current message")
                response = self.client.models.generate_content(
                    model=self.model_name,
                    contents=prompt_contents,
                    config=types.GenerateContentConfig(
                        system_instruction=system_instruction,
                        temperature=self.temperature,
                        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
                    ),
                )
                _log_token_usage(response, purpose, attempt)
                if response and getattr(response, "text", None):
                    return self.strip_code_fences(response.text)
                logger.warning(f"Empty response received on attempt {attempt}.")
                return str()
            except Exception as e:
                logger.warning("AI token usage after request: %s (attempt %s): unavailable (request failed).", purpose, attempt)
                err_str = str(e)
                if "429" in err_str or "503" in err_str or "Quota exceeded" in err_str:
                    match = re.search(r"retry in (\d+(?:\.\d+)?)s", err_str, re.IGNORECASE)
                    suggested_delay = float(match.group(1)) + 2.0 if match else max(self.retry_delay * (2 ** (attempt - 1)), 25.0)
                    logger.warning(
                        "⚠️ Rate/Quota limit hit. Raw Gemini error: %s. Sleeping %.1fs before retry (attempt %s/%s)...",
                        err_str,
                        suggested_delay,
                        attempt,
                        self.attempt_limit,
                    )
                    time.sleep(suggested_delay)
                elif attempt < self.attempt_limit:
                    logger.warning(f"Single-shot generation error (attempt {attempt}/{self.attempt_limit}): {e}")
                    time.sleep(self.retry_delay * attempt)
                else:
                    raise

        raise RuntimeError("Single-shot generation failed after reaching max attempts.")


class AgentSessionBackend(BaseAICommunicator):
    """
    Manages a Gemini Agent Session that maintains state across interactions
    via a persistent environment_id.
    """

    def __init__(
        self,
        client: Optional[genai.Client] = None,
        agent_name: str = "antigravity-preview-05-2026",
        agent_type: str = "antigravity",
        model_name: str = "gemini-flash-latest",
        attempt_limit: int = 5,
        retry_delay: float = 10.0,
        context_reset_interval: int = 7,
        environment_id: Optional[str] = None,
        verbose: bool = False,
    ):
        super().__init__(client=client, model_name=model_name, verbose=verbose)
        self.agent_name = agent_name
        self.agent_type = agent_type
        self.attempt_limit = attempt_limit
        self.retry_delay = retry_delay
        self.context_reset_interval = context_reset_interval
        self.environment_id = environment_id
        self.last_interaction_id: Optional[str] = None
        self.turn_counter = 0

    def generate(
        self,
        system_instruction: str,
        contents: Union[MultimodalBatch, List[Any], str],
        reset_session: bool = False,
        **kwargs,
    ) -> str:
        batch = MultimodalBatch.from_contents(contents)
        purpose = kwargs.get("purpose", "unspecified request")
        self.turn_counter += 1

        system_changed = getattr(self, "active_system_instruction", None) != system_instruction
        reset_due_to_interval = (
            self.turn_counter > 1
            and (self.turn_counter - 1) % self.context_reset_interval == 0
        )
        if reset_session or system_changed or reset_due_to_interval:
            logger.info(
                "🔄 Resetting agent turn history and environment for %s "
                "to align with the current system prompt...",
                purpose,
            )
            self.close()
            self.last_interaction_id = None
            self.active_system_instruction = system_instruction
            self.turn_counter = 1

        multimodal_input = batch.to_agent_multimodal_input()

        agent_config_payload = {
            "type": self.agent_type,
            "model": self.model_name,
        }

        for attempt in range(1, self.attempt_limit + 1):
            try:
                logger.info(
                    "🤖 Agent interaction: %s (attempt %s/%s, env: %s)...",
                    purpose, attempt, self.attempt_limit, self.environment_id or "remote",
                )

                env_param = self.environment_id if self.environment_id else "remote"
                interaction_params: Dict[str, Any] = {
                    "agent": self.agent_name,
                    "agent_config": agent_config_payload,
                    "environment": env_param,
                    "input": multimodal_input,
                    "system_instruction": system_instruction,
                }
                if kwargs.get("use_code_execution"):
                    interaction_params["tools"] = [{"type": "code_execution"}]

                if self.last_interaction_id:
                    interaction_params["previous_interaction_id"] = self.last_interaction_id

                _log_token_count(
                    self.client, self.model_name, [_interaction_count_contents(multimodal_input)],
                    interaction_params.get("system_instruction"), purpose, attempt,
                    "visible current input only; agent history, tools and internal instructions excluded",
                )
                interaction = self.client.interactions.create(**interaction_params)
                self.environment_id = getattr(interaction, "environment_id", None) or self.environment_id
                self.last_interaction_id = getattr(interaction, "id", self.last_interaction_id)
                _log_token_usage(interaction, purpose, attempt)
                if kwargs.get("use_code_execution"):
                    steps = getattr(interaction, "steps", None) or []
                    calls = sum(
                        1 for step in steps
                        if _usage_value(step, "type") == "code_execution_call"
                    )
                    results = sum(
                        1 for step in steps
                        if _usage_value(step, "type") == "code_execution_result"
                    )
                    logger.info(
                        "Agent code execution for %s: %s call(s), %s result(s) visible.",
                        purpose, calls, results,
                    )
                    if not calls or not results:
                        logger.warning(
                            "No code execution call and result were both visible for %s; "
                            "calculations are not verified by this log.", purpose,
                        )

                if self.verbose:
                    self._log_interaction(interaction)

                output_text = getattr(interaction, "output_text", "")
                if not output_text and hasattr(interaction, "outputs") and interaction.outputs:
                    output_text = "\n".join([str(o) for o in interaction.outputs])

                if output_text:
                    return self.strip_code_fences(output_text)

            except Exception as e:
                logger.warning("AI token usage after request: %s (attempt %s): unavailable (request failed).", purpose, attempt)
                if getattr(e, "status_code", None) == 400 or (
                    isinstance(e, errors.APIError) and e.code == 400
                ):
                    raise
                err_str = str(e)
                if "429" in err_str or "503" in err_str or "Quota exceeded" in err_str:
                    match = re.search(r"retry in (\d+(?:\.\d+)?)s", err_str, re.IGNORECASE)
                    suggested_delay = float(match.group(1)) + 2.0 if match else max(self.retry_delay * (2 ** (attempt - 1)), 35.0)
                    logger.warning(
                        "⚠️ Rate/Quota limit hit. Raw Gemini error: %s. Sleeping %.1fs before retry (attempt %s/%s)...",
                        err_str,
                        suggested_delay,
                        attempt,
                        self.attempt_limit,
                    )
                    time.sleep(suggested_delay)
                elif attempt < self.attempt_limit:
                    logger.warning(f"Agent API error (attempt {attempt}/{self.attempt_limit}): {e}")
                    time.sleep(self.retry_delay)
                else:
                    raise

        raise RuntimeError("Agent interaction failed after max attempts.")

    def _log_interaction(self, interaction) -> None:
        steps = getattr(interaction, "steps", []) or []
        for step in steps:
            step_type = getattr(step, "type", "")
            summary = getattr(step, "summary", None)
            if summary:
                logger.info(f"  🧠 [Agent Step ({step_type})]: {summary}")

    def close(self) -> None:
        """Tears down the remote environment sandbox to release quotas and resources."""
        if self.environment_id:
            environment_id = self.environment_id
            try:
                _delete_environment(self.client, environment_id)
                self.environment_id = None
            finally:
                self.last_interaction_id = None


# =======================================================================
# 3. Mode: With Remote Agent (Remote Sandbox + GCS Staging)
# =======================================================================

class BatchAPIBackend(BaseAICommunicator):
    """Runs a single request through the Gemini Batch API and returns the generated text."""

    class _BatchJobCleanupError(RuntimeError):
        """Indicates a terminal batch job could not be deleted."""

    def __init__(
        self,
        client: Optional[genai.Client] = None,
        model_name: str = "gemini-flash-latest",
        temperature: float = 0.1,
        attempt_limit: int = 5,
        retry_delay: float = 10.0,
        verbose: bool = False,
    ):
        super().__init__(client=client, model_name=model_name, temperature=temperature, verbose=verbose)
        self.attempt_limit = attempt_limit
        self.retry_delay = retry_delay

    @staticmethod
    def _extract_text_from_batch_response(response_obj: Any) -> str:
        """Normalize a batch response object/dict into a plain text string."""
        if response_obj is None:
            return ""

        response = response_obj
        if isinstance(response_obj, dict):
            response = response_obj.get("response")
        elif hasattr(response_obj, "response"):
            response = response_obj.response

        if response is None:
            return ""

        if isinstance(response, dict):
            candidates = response.get("candidates", [])
            if not candidates:
                return str(response).strip()
        else:
            candidates = getattr(response, "candidates", []) or []

        for candidate in candidates:
            if isinstance(candidate, dict):
                content = candidate.get("content", {})
                parts = content.get("parts", [])
            else:
                content = getattr(candidate, "content", None)
                parts = getattr(content, "parts", []) if content is not None else []

            for part in parts:
                if isinstance(part, dict):
                    text = part.get("text")
                else:
                    text = getattr(part, "text", None)
                if text:
                    return text.strip()

        if isinstance(response, dict):
            text = response.get("text")
            if text:
                return str(text).strip()
        else:
            text = getattr(response, "text", None)
            if text:
                return str(text).strip()

        return ""

    def _delete_batch_job(self, job_name: str) -> None:
        """Delete a completed batch job and report cleanup failures explicitly."""
        try:
            deletion = self.client.batches.delete(name=job_name)
            deletion_error = getattr(deletion, "error", None)
            if deletion_error:
                raise RuntimeError(str(deletion_error))
            if getattr(deletion, "done", None) is False:
                raise RuntimeError("Batch job deletion operation is still pending.")
        except Exception as exc:
            logger.exception("Failed to delete completed batch job %s.", job_name)
            raise self._BatchJobCleanupError(
                f"Batch job completed but could not be deleted: {job_name}: {exc}"
            ) from exc

        logger.info("Deleted completed batch job: %s", job_name)

    def generate(
        self,
        system_instruction: str,
        contents: Union[MultimodalBatch, List[Any], str],
        **kwargs,
    ) -> str:
        batch = MultimodalBatch.from_contents(contents)
        purpose = kwargs.get("purpose", "unspecified request")
        batch_contents = batch.to_chat_contents()

        request = types.InlinedRequest(
            model=self.model_name,
            contents=batch_contents,
            config=types.GenerateContentConfig(
                system_instruction=system_instruction,
                temperature=self.temperature,
                automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True),
            ),
        )

        for attempt in range(1, self.attempt_limit + 1):
            job_name = None
            terminal_job = False
            try:
                logger.info("📦 Batch API request: %s (attempt %s/%s)...", purpose, attempt, self.attempt_limit)
                _log_token_count(self.client, self.model_name, [batch_contents], system_instruction, purpose, attempt, "system and current message")
                job = self.client.batches.create(
                    model=self.model_name,
                    src=[request],
                    config=types.CreateBatchJobConfig(display_name=f"academic_pipeline_batch_{int(time.time())}"),
                )
                job_name = getattr(job, "name", None)
                if not job_name:
                    raise ValueError("Batch job returned without a name.")

                while True:
                    current_job = self.client.batches.get(name=job_name)
                    state = getattr(current_job, "state", None)
                    if state is None:
                        break

                    state_name = state.name if hasattr(state, "name") else str(state)
                    logger.info("⏳ Batch job state: %s", state_name)
                    if state_name in {"JOB_STATE_SUCCEEDED", "JOB_STATE_FAILED", "JOB_STATE_CANCELLED", "JOB_STATE_EXPIRED"}:
                        terminal_job = True
                        break
                    time.sleep(10)

                if getattr(current_job, "state", None) is not None:
                    current_state = current_job.state.name if hasattr(current_job.state, "name") else str(current_job.state)
                    if current_state == "JOB_STATE_FAILED":
                        raise RuntimeError(f"Batch job failed: {getattr(current_job, 'error', None)}")
                    if current_state in {"JOB_STATE_CANCELLED", "JOB_STATE_EXPIRED"}:
                        raise RuntimeError(f"Batch job ended in non-success state: {current_state}")

                dest = getattr(current_job, "dest", None)
                if getattr(dest, "inlined_responses", None):
                    for item in dest.inlined_responses:
                        response = _usage_value(item, "response")
                        _log_token_usage(response, purpose, attempt)
                        text = self._extract_text_from_batch_response(item)
                        if text:
                            return text
                elif getattr(dest, "gcs_uri", None):
                    logger.warning("Batch job output is GCS-backed; direct inline response extraction is unavailable.")

                if not getattr(dest, "inlined_responses", None):
                    _log_token_usage(None, purpose, attempt)
                if getattr(current_job, "state", None) is None:
                    logger.warning("Batch job state was unavailable; returning empty response.")
                return ""

            except self._BatchJobCleanupError:
                raise
            except Exception as e:
                logger.warning("AI token usage after request: %s (attempt %s): unavailable (request failed).", purpose, attempt)
                err_str = str(e)
                if "429" in err_str or "503" in err_str or "Quota exceeded" in err_str:
                    match = re.search(r"retry in (\d+(?:\.\d+)?)s", err_str, re.IGNORECASE)
                    suggested_delay = float(match.group(1)) + 2.0 if match else max(self.retry_delay * (2 ** (attempt - 1)), 25.0)
                    logger.warning(
                        "⚠️ Rate/Quota limit hit. Raw Gemini error: %s. Sleeping %.1fs before retry (attempt %s/%s)...",
                        err_str,
                        suggested_delay,
                        attempt,
                        self.attempt_limit,
                    )
                    time.sleep(suggested_delay)
                elif attempt < self.attempt_limit:
                    logger.warning(f"Batch API error (attempt {attempt}/{self.attempt_limit}): {e}")
                    time.sleep(self.retry_delay)
                else:
                    raise
            finally:
                if job_name and terminal_job:
                    self._delete_batch_job(job_name)

        raise RuntimeError("Batch API generation failed after reaching max attempts.")


class RemoteSandboxBackend(BaseAICommunicator):
    """
    Executes in a Google Cloud remote sandbox environment.
    Uses GCS for staging and persistent artifact transfer.
    Keeps remote Python execution minimal (fetch, generate text, upload).
    """

    def __init__(
        self,
        client: Optional[genai.Client] = None,
        bucket_name: Optional[str] = None,
        agent_name: str = "antigravity-preview-05-2026",
        attempt_limit: int = 3,
        retry_delay: float = 15.0,
        verbose: bool = False,
    ):
        super().__init__(client=client, verbose=verbose)
        self.bucket_name = bucket_name or os.environ.get("GCS_BUCKET_NAME")
        if not self.bucket_name:
            raise ValueError("GCS bucket name must be provided via --bucket-name or GCS_BUCKET_NAME env.")
        self.agent_name = agent_name
        self.attempt_limit = attempt_limit
        self.retry_delay = retry_delay
        self.last_environment_id: Optional[str] = None

    @staticmethod
    def get_gcloud_access_token() -> str:
        """Fetches active GCP OAuth access token from local gcloud CLI."""
        try:
            return subprocess.check_output(
                ["gcloud", "auth", "print-access-token"], text=True
            ).strip()
        except subprocess.CalledProcessError:
            raise RuntimeError("Failed to fetch GCP access token. Ensure 'gcloud auth login' is completed.")

    def upload_to_gcs(self, file_path: Path, prefix: str = "processing_queue") -> str:
        """Uploads a local file to GCS if not already present."""
        safe_filename = file_path.name.replace(" ", "_")
        gcs_target_uri = f"gs://{self.bucket_name}/{prefix}/{safe_filename}"

        try:
            subprocess.run(
                ["gcloud", "storage", "ls", gcs_target_uri],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            logger.info(f"⚡ {file_path.name} already in GCS. Skipping upload.")
            return gcs_target_uri
        except subprocess.CalledProcessError:
            pass

        logger.info(f"🔄 Uploading {file_path.name} -> {gcs_target_uri}...")
        subprocess.run(["gcloud", "storage", "cp", str(file_path), gcs_target_uri], check=True)
        return gcs_target_uri

    def download_from_gcs(self, gcs_path: str, local_path: Path) -> None:
        """Downloads a result file from GCS."""
        gcs_uri = f"gs://{self.bucket_name}/{gcs_path}"
        logger.info(f"📥 Downloading result: {gcs_uri} -> {local_path}...")
        local_path.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["gcloud", "storage", "cp", gcs_uri, str(local_path)], check=True)

    def generate(
        self,
        system_instruction: str,
        contents: Union[MultimodalBatch, List[Any], str],
        output_filename: str = "output_artifact.xml",
        **kwargs,
    ) -> str:
        """
        Runs remote sandbox execution.
        Uploads generated artifact to GCS and downloads to local destination.
        """
        batch = MultimodalBatch.from_contents(contents)
        purpose = kwargs.get("purpose", "unspecified request")
        gcp_token = self.get_gcloud_access_token()
        api_key = os.environ.get("GEMINI_API_KEY")
        gcs_upload_path = f"output/{output_filename}"
        bucket_upload_url = (
            f"https://storage.googleapis.com/upload/storage/v1/b/{self.bucket_name}/o"
            f"?uploadType=media&name={gcs_upload_path}"
        )

        prompt_body = batch.text

        # Minimal Python execution code in remote sandbox (Requirement 8)
        execution_prompt = prompt_fragment(
            "agent/runtime_fragments.md",
            "sandbox-upload",
            prompt_body=f'{prompt_body}',
            output_filename=f'{output_filename}',
            output_filename_2=f'{output_filename}',
            output_filename_3=f'{output_filename}',
            bucket_upload_url=f'{bucket_upload_url}',
            gcp_token=f'{gcp_token}',
        )
        remote_input = batch.to_remote_input(execution_prompt)

        prompt_snapshot_path = kwargs.get("prompt_snapshot_path")
        if prompt_snapshot_path:
            redacted_prompt = execution_prompt.replace(gcp_token, "[REDACTED_GCP_TOKEN]")
            snapshot_path = Path(prompt_snapshot_path)
            snapshot_path.parent.mkdir(parents=True, exist_ok=True)
            snapshot_path.write_text(
                "# AI Prompt Snapshot\n\n"
                "## System Instructions (remote inline source)\n\n"
                + system_instruction.strip()
                + "\n\n## Remote Execution Prompt\n\n"
                + redacted_prompt.strip()
                + "\n",
                encoding="utf-8",
            )
            logger.info("📝 Wrote remote AI prompt snapshot: %s", snapshot_path)

        logger.info("🚀 Provisioning remote execution sandbox for %s...", purpose)
        for attempt in range(1, self.attempt_limit + 1):
            logger.info("Remote interaction: %s (attempt %s/%s)...", purpose, attempt, self.attempt_limit)
            try:
                logger.warning(
                    "AI input token count before request: %s (attempt %s): unavailable "
                    "(remote agent model is not specified; managed context and tools are not visible).",
                    purpose, attempt,
                )
                interaction = self.client.interactions.create(
                    agent=self.agent_name,
                    input=remote_input,
                    environment={
                        "type": "remote",
                        "sources": [
                            {
                                "type": "inline",
                                "target": ".agents/AGENTS.md",
                                "content": system_instruction,
                            }
                        ],
                        "network": {
                            "allowlist": [
                                {
                                    "domain": "storage.googleapis.com",
                                    "transform": {"Authorization": f"Bearer {gcp_token}"},
                                },
                                {"domain": "*"},
                            ]
                        },
                        "env": {
                            "GEMINI_API_KEY": api_key,
                        },
                    },
                )
                self.last_environment_id = getattr(interaction, "environment_id", None)
                _log_token_usage(interaction, purpose, attempt)

                if self.verbose:
                    logger.info("\n🔍 Agent Finished Execution. Output:\n" + "=" * 60)
                    logger.info(interaction.output_text)
                    logger.info("=" * 60 + "\n")

                local_dest = Path("output") / "remote_downloads" / output_filename
                self.download_from_gcs(gcs_upload_path, local_dest)
                if local_dest.exists():
                    return local_dest.read_text(encoding="utf-8")
                return getattr(interaction, "output_text", "")

            except Exception as e:
                logger.warning("AI token usage after request: %s (attempt %s): unavailable (request failed).", purpose, attempt)
                logger.warning(f"⚠️ Remote Sandbox Error (Attempt {attempt}/{self.attempt_limit}): {e}")
                if attempt < self.attempt_limit:
                    time.sleep(self.retry_delay)
                else:
                    raise
            finally:
                self.close()

        raise RuntimeError("Remote sandbox execution failed.")

    def close(self) -> None:
        """Tears down the remote sandbox environment created during execution."""
        if self.last_environment_id:
            environment_id = self.last_environment_id
            _delete_environment(self.client, environment_id)
            self.last_environment_id = None
