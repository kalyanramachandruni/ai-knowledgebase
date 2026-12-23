from __future__ import annotations

import json

from openai import AsyncOpenAI

from app.domain.curation.ports import CurationResult, ExtractionSchema
from app.infrastructure.llm.prompts import EXTRACTION_SYSTEM_PROMPT, MERGE_SYSTEM_PROMPT, MERGE_TOOL_DESCRIPTION, TOOL_DESCRIPTION, TOOL_NAME, _BRIEF_INSTRUCTION, _NO_BRIEF_INSTRUCTION, merge_schema


class OpenAIExtractionAdapter:
    """Implements app.domain.curation.ports.LLMCurationPort using OpenAI
    function calling to force structured output matching ExtractionSchema.
    Same port as AnthropicExtractionAdapter — swapping providers is a config
    change (LLM_PROVIDER env var), not a code change anywhere else."""

    def __init__(self, api_key: str, model: str, *, client: AsyncOpenAI | None = None) -> None:
        self._model = model
        self._client = client or AsyncOpenAI(api_key=api_key)

    async def extract(self, raw_text: str, schema: ExtractionSchema, *, source_url: str | None = None) -> CurationResult:
        content = f"SOURCE_URL: {source_url}\n\n{raw_text}" if source_url else raw_text
        response = await self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT},
                {"role": "user", "content": content},
            ],
            tools=[
                {
                    "type": "function",
                    "function": {
                        "name": TOOL_NAME,
                        "description": TOOL_DESCRIPTION,
                        "parameters": schema.json_schema,
                    },
                }
            ],
            tool_choice={"type": "function", "function": {"name": TOOL_NAME}},
        )

        tool_call = response.choices[0].message.tool_calls[0]
        data = json.loads(tool_call.function.arguments)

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
        response = await self._client.chat.completions.create(
            model=self._model,
            messages=[
                {"role": "system", "content": merge_prompt},
                {"role": "user", "content": user_content},
            ],
            tools=[{
                "type": "function",
                "function": {
                    "name": TOOL_NAME,
                    "description": MERGE_TOOL_DESCRIPTION,
                    "parameters": merge_schema(schema.json_schema),
                },
            }],
            tool_choice={"type": "function", "function": {"name": TOOL_NAME}},
        )
        tool_call = response.choices[0].message.tool_calls[0]
        data = json.loads(tool_call.function.arguments)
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

    EMBEDDING_MODEL = "text-embedding-3-small"
    _EMBEDDING_DIMENSIONS = 1024

    async def embed(self, texts: list[str]) -> list[list[float]]:
        response = await self._client.embeddings.create(
            model=self.EMBEDDING_MODEL,
            input=texts,
            dimensions=self._EMBEDDING_DIMENSIONS,
        )
        return [item.embedding for item in sorted(response.data, key=lambda x: x.index)]
