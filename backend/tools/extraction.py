"""Vision provider adapter. The orchestrator talks to ``VisionProvider``; ``AnthropicProvider``
is the one real implementation. API keys stay server-side (environment / ``ant auth login``)."""

from __future__ import annotations

import json
import logging
from typing import Protocol, TypeVar

from pydantic import BaseModel

from .. import prompts
from ..schemas import ExtractedInvoice, IdentifyResult, RecoveryDecision
from .image import ModelImage

log = logging.getLogger(__name__)
T = TypeVar("T", bound=BaseModel)


class ProviderError(RuntimeError):
    """The provider could not produce a usable answer; message is safe to show users."""


class VisionProvider(Protocol):
    def identify(self, images: list[ModelImage]) -> IdentifyResult: ...

    def extract(
        self,
        images: list[ModelImage],
        fields: list[str] | None = None,
        previous: dict | None = None,
        issues: list[dict] | None = None,
        alternate: bool = False,
    ) -> ExtractedInvoice: ...

    def decide(self, images: list[ModelImage], values: dict, issues: list[dict], history: list[dict]) -> RecoveryDecision: ...


def _image_blocks(images: list[ModelImage]) -> list[dict]:
    blocks: list[dict] = []
    for im in images:
        blocks.append({"type": "text", "text": im.label})
        blocks.append({"type": "image", "source": {"type": "base64", "media_type": im.media_type, "data": im.data_b64}})
    return blocks


def _ids(images: list[ModelImage]) -> str:
    return ", ".join(im.image_id for im in images)


class AnthropicProvider:
    def __init__(self, model: str, effort: str = "high", second_model: str | None = None):
        import anthropic

        self._anthropic = anthropic
        self.client = anthropic.Anthropic(max_retries=3)
        self.model = model
        self.second_model = second_model
        self.effort = effort

    def _call(self, schema: type[T], images: list[ModelImage], instruction: str, model: str | None = None) -> T:
        a = self._anthropic
        try:
            resp = self.client.beta.messages.parse(
                model=model or self.model,
                max_tokens=16000,
                system=prompts.SYSTEM,
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                output_config={"effort": self.effort},
                output_format=schema,
                messages=[{"role": "user", "content": [*_image_blocks(images), {"type": "text", "text": instruction}]}],
            )
        except a.AuthenticationError as exc:
            raise ProviderError("The vision provider rejected the credentials. Check the server's API key.") from exc
        except a.RateLimitError as exc:
            raise ProviderError("The vision provider is rate limiting requests. Try again later.") from exc
        except a.BadRequestError as exc:
            log.warning("provider bad request: %s", getattr(exc, "request_id", None))
            raise ProviderError(f"The vision provider rejected the request: {exc.message}") from exc
        except a.APIStatusError as exc:
            raise ProviderError(f"The vision provider returned HTTP {exc.status_code}.") from exc
        except a.APIConnectionError as exc:
            raise ProviderError("Could not reach the vision provider.") from exc
        if resp.stop_reason == "refusal":
            raise ProviderError("The vision provider declined to process this document.")
        if resp.stop_reason == "max_tokens":
            raise ProviderError("The vision provider's answer was cut off (output too long).")
        if resp.parsed_output is None:
            raise ProviderError("The vision provider returned no structured answer.")
        return resp.parsed_output

    def identify(self, images: list[ModelImage]) -> IdentifyResult:
        return self._call(IdentifyResult, images, prompts.IDENTIFY)

    def extract(self, images, fields=None, previous=None, issues=None, alternate=False) -> ExtractedInvoice:
        ids = _ids(images)
        if alternate:
            text = prompts.ALTERNATE.format(images=ids, fields=", ".join(fields or []) or "all fields")
            return self._call(ExtractedInvoice, images, text, model=self.second_model)
        if fields:
            text = prompts.FOCUSED.format(
                images=ids,
                fields=", ".join(fields),
                previous=json.dumps(previous or {}, indent=1),
                issues=json.dumps(issues or [], indent=1),
            )
        else:
            text = prompts.EXTRACT.format(images=ids)
        return self._call(ExtractedInvoice, images, text)

    def decide(self, images, values, issues, history) -> RecoveryDecision:
        text = prompts.DECIDE.format(
            images=_ids(images),
            image_list="\n".join(f"- {im.label}" for im in images),
            values=json.dumps(values, indent=1),
            issues=json.dumps(issues, indent=1),
            history=json.dumps(history, indent=1) if history else "none",
        )
        return self._call(RecoveryDecision, images, text)


def make_provider(settings) -> VisionProvider:
    if settings.provider == "anthropic":
        return AnthropicProvider(settings.model, settings.effort, settings.second_model)
    raise ValueError(f"Unknown provider {settings.provider!r}")
