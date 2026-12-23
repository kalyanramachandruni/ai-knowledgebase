from __future__ import annotations

import json

import httpx
from anthropic import AsyncAnthropic

from app.domain.curation.ports import CurationResult, ExtractionSchema
from app.infrastructure.llm.prompts import EXTRACTION_SYSTEM_PROMPT, MERGE_SYSTEM_PROMPT, MERGE_TOOL_DESCRIPTION, TOOL_DESCRIPTION, TOOL_NAME, _BRIEF_INSTRUCTION, _NO_BRIEF_INSTRUCTION, merge_schema


class AnthropicExtractionAdapter:
    """Implements app.domain.curation.ports.LLMCurationPort using Claude's
    tool-use feature to force structured output matching ExtractionSchema."""

    EMBEDDING_MODEL = "voyage-3"

    def __init__(self, api_key: str, model: str, *, client: AsyncAnthropic | None = None, voyage_api_key: str = "") -> None:
        self._model = model
        self._client = client or AsyncAnthropic(api_key=api_key)
        self._voyage_api_key = voyage_api_key

    async def extract(self, raw_text: str, schema: ExtractionSchema, *, source_url: str | None = None) -> CurationResult:
        content = f"SOURCE_URL: {source_url}\n\n{raw_text}" if source_url else raw_text
        response = await self._client.messages.create(
            model=self._model,
            max_tokens=4096,
            system=EXTRACTION_SYSTEM_PROMPT,
            tools=[{"name": TOOL_NAME, "description": TOOL_DESCRIPTION, "input_schema": schema.json_schema}],
            tool_choice={"type": "tool", "name": TOOL_NAME},
            messages=[{"role": "user", "content": content}],
        )

        tool_use_block = next(block for block in response.content if block.type == "tool_use")
        data = tool_use_block.input

        return CurationResult(
            process_overview=data.get("process_overview", {}),
            process_steps=data.get("process_steps", []),
            rules=data.get("rules", []),
            policies=data.get("policies", []),
            sla_target=data.get("sla_target"),
            escalations=data.get("escalations", []),
            roles=data.get("roles", []),
            tools=data.get("tools", []),
            raw_model_output=data,
        )

    async def merge(self, existing: CurationResult, incoming: CurationResult, schema: ExtractionSchema, *, brief: str | None = None) -> tuple[CurationResult, bool]:
        user_content = (
            "EXISTING KNOWLEDGE PRODUCT:\n"
            + json.dumps({
                "process_steps": existing.process_steps,
                "rules": existing.rules,
                "policies": existing.policies,
                "sla_target": existing.sla_target,
                "escalations": existing.escalations,
                "roles": existing.roles,
                "tools": existing.tools,
            }, indent=2)
            + "\n\nNEW CURATION FROM ADDITIONAL PAGE:\n"
            + json.dumps({
                "process_steps": incoming.process_steps,
                "rules": incoming.rules,
                "policies": incoming.policies,
                "sla_target": incoming.sla_target,
                "escalations": incoming.escalations,
                "roles": incoming.roles,
                "tools": incoming.tools,
            }, indent=2)
        )
        brief_instruction = _BRIEF_INSTRUCTION.format(brief=brief) if brief else _NO_BRIEF_INSTRUCTION
        merge_prompt = MERGE_SYSTEM_PROMPT.format(brief_instruction=brief_instruction)
        response = await self._client.messages.create(
            model=self._model,
            max_tokens=4096,
            system=merge_prompt,
            tools=[{"name": TOOL_NAME, "description": MERGE_TOOL_DESCRIPTION, "input_schema": merge_schema(schema.json_schema)}],
            tool_choice={"type": "tool", "name": TOOL_NAME},
            messages=[{"role": "user", "content": user_content}],
        )
        tool_use_block = next(block for block in response.content if block.type == "tool_use")
        data = tool_use_block.input
        return (
            CurationResult(
                process_overview=data.get("process_overview", {}),
                process_steps=data.get("process_steps", []),
                rules=data.get("rules", []),
                policies=data.get("policies", []),
                sla_target=data.get("sla_target"),
                escalations=data.get("escalations", []),
                roles=data.get("roles", []),
                tools=data.get("tools", []),
                raw_model_output=data,
            ),
            bool(data.get("relevant", True)),
        )

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not self._voyage_api_key:
            raise ValueError("VOYAGE_API_KEY is not set — required for embeddings with the Anthropic provider")
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                "https://api.voyageai.com/v1/embeddings",
                headers={"Authorization": f"Bearer {self._voyage_api_key}", "Content-Type": "application/json"},
                json={"input": texts, "model": self.EMBEDDING_MODEL},
                timeout=60.0,
            )
            resp.raise_for_status()
            data = resp.json()
        return [item["embedding"] for item in sorted(data["data"], key=lambda x: x["index"])]
